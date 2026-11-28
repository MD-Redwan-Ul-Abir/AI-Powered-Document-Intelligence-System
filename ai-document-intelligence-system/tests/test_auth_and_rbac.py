"""Tests for User/UserSession auth lifecycle, revocation, RBAC, hierarchy, and migration."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import fakeredis.aioredis
import pytest
from alembic.config import Config
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, inspect, update

from alembic import command
from app.api.dependencies import assert_hierarchy_access, get_dispatcher
from app.core.config import Settings, get_settings
from app.core.redis import close_redis_client
from app.core.security import AuthPrincipal
from app.db.models import User, UserRole
from app.main import create_app
from app.services.auth_service import AuthService
from app.services.llm_clients import DeterministicHashEmbeddingClient
from app.workers.tasks import execute_document_job_async
from tests.conftest import FakeJobDispatcher, MockInvoiceLLMClient, make_digital_pdf_bytes

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

_PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _make_auth_settings(base: Settings) -> Settings:
    """Build auth-enabled Settings for RBAC and session tests."""
    return base.model_copy(
        update={
            "auth_enabled": True,
            "api_key": "integration-service-api-key-1234",
            "jwt_secret_key": "integration-jwt-signing-secret-32-bytes!",
            "jwt_algorithm": "HS256",
            "jwt_access_token_expire_minutes": 15,
            "jwt_refresh_token_expire_days": 7,
            "rate_limit_enabled": True,
            "rate_limit_requests_per_minute": 200,
        }
    )


async def _login_user(client: AsyncClient, email: str, password: str) -> dict[str, Any]:
    """Authenticate via /api/v1/auth/login and return parsed JSON token payload."""
    resp = await client.post("/api/v1/auth/login", json={"email": email, "password": password})
    assert resp.status_code == 200
    return dict(resp.json())


def test_alembic_0002_upgrade_and_downgrade(tmp_path: Path) -> None:
    """Verify 0002_user_sessions_and_rbac cleanly upgrades and downgrades SQLite schema."""
    db_path = tmp_path / "alembic_test.db"
    cfg = Config(str(_PROJECT_ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(_PROJECT_ROOT / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite+aiosqlite:///{db_path}")

    command.upgrade(cfg, "head")
    sync_engine = create_engine(f"sqlite:///{db_path}")
    try:
        tables = set(inspect(sync_engine).get_table_names())
        assert {"documents", "users", "user_sessions"} <= tables

        command.downgrade(cfg, "0001_initial_schema")
        after_down = set(inspect(sync_engine).get_table_names())
        assert "documents" in after_down
        assert "users" not in after_down
        assert "user_sessions" not in after_down

        command.upgrade(cfg, "head")
        after_up = set(inspect(sync_engine).get_table_names())
        assert {"users", "user_sessions"} <= after_up
    finally:
        sync_engine.dispose()


async def test_auth_login_refresh_rotation_reuse_detection_and_logout(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Test login, /me, refresh rotation, reuse detection, logout, and inactive/deleted users."""
    cfg = _make_auth_settings(test_settings)
    redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(
        settings=cfg,
        session_factory_override=session_factory,
        redis_override=redis_client,
    )
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_dispatcher] = lambda: FakeJobDispatcher()

    async with session_factory() as session:
        service = AuthService(session=session, settings=cfg, redis=redis_client)
        active_user = await service.create_user(
            email="Reviewer@Example.com",
            password="StrongPassword!1",
            full_name="Lead Reviewer",
            role=UserRole.REVIEWER,
        )
        inactive_user = await service.create_user(
            email="inactive@example.com",
            password="StrongPassword!1",
            role=UserRole.VIEWER,
            is_active=False,
        )
        deleted_user = await service.create_user(
            email="deleted@example.com",
            password="StrongPassword!1",
            role=UserRole.VIEWER,
        )
        await session.execute(
            update(User).where(User.id == deleted_user.id).values(deleted_at=datetime.now(UTC))
        )
        await session.commit()

    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            # Bad password, inactive user, and soft-deleted user cannot log in
            assert (
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": "reviewer@example.com", "password": "WrongPassword"},
                )
            ).status_code == 401
            assert (
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": inactive_user.email, "password": "StrongPassword!1"},
                )
            ).status_code == 401
            assert (
                await client.post(
                    "/api/v1/auth/login",
                    json={"email": deleted_user.email, "password": "StrongPassword!1"},
                )
            ).status_code == 401

            # Successful login + /me profile
            tokens1 = await _login_user(client, "reviewer@example.com", "StrongPassword!1")
            access1 = tokens1["access_token"]
            refresh1 = tokens1["refresh_token"]

            me = await client.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {access1}"},
            )
            assert me.status_code == 200
            me_body = me.json()
            assert me_body["email"] == "reviewer@example.com"
            assert me_body["role"] == "reviewer"
            assert me_body["auth_method"] == "jwt"

            # Refresh rotation issues new pair and invalidates prior tokens
            refreshed = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": refresh1},
            )
            assert refreshed.status_code == 200
            tokens2 = refreshed.json()
            access2 = tokens2["access_token"]
            refresh2 = tokens2["refresh_token"]
            assert refresh2 != refresh1
            assert access2 != access1

            # Old access token JTI was revoked on rotation
            assert (
                await client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {access1}"},
                )
            ).status_code == 401

            # New access token works
            assert (
                await client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {access2}"},
                )
            ).status_code == 200

            # Replaying old refresh1 detects reuse and revokes the entire session family
            reuse_resp = await client.post(
                "/api/v1/auth/refresh",
                json={"refresh_token": refresh1},
            )
            assert reuse_resp.status_code == 401
            assert (
                await client.post(
                    "/api/v1/auth/refresh",
                    json={"refresh_token": refresh2},
                )
            ).status_code == 401
            assert (
                await client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {access2}"},
                )
            ).status_code == 401

            # Fresh login -> explicit logout revokes both Redis and DB session
            tokens3 = await _login_user(client, "reviewer@example.com", "StrongPassword!1")
            access3 = tokens3["access_token"]
            refresh3 = tokens3["refresh_token"]

            out_resp = await client.post(
                "/api/v1/auth/logout",
                headers={"Authorization": f"Bearer {access3}"},
                json={"refresh_token": refresh3},
            )
            assert out_resp.status_code == 200
            assert out_resp.json()["revoked"] is True

            assert (
                await client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {access3}"},
                )
            ).status_code == 401
            assert (
                await client.post(
                    "/api/v1/auth/refresh",
                    json={"refresh_token": refresh3},
                )
            ).status_code == 401

            # Even if Redis is flushed, DB revocation still blocks access3
            await redis_client.flushall()
            assert (
                await client.get(
                    "/api/v1/auth/me",
                    headers={"Authorization": f"Bearer {access3}"},
                )
            ).status_code == 401

            # Deactivating an already-logged-in user immediately revokes access on next request
            tokens4 = await _login_user(client, "reviewer@example.com", "StrongPassword!1")
            access4 = tokens4["access_token"]
            assert (
                await client.get(
                    "/api/v1/documents",
                    headers={"Authorization": f"Bearer {access4}"},
                )
            ).status_code == 200

            async with session_factory() as session:
                await session.execute(
                    update(User).where(User.id == active_user.id).values(is_active=False)
                )
                await session.commit()

            assert (
                await client.get(
                    "/api/v1/documents",
                    headers={"Authorization": f"Bearer {access4}"},
                )
            ).status_code == 401

            # Reactivating but downgrading role in DB enforces DB role immediately
            async with session_factory() as session:
                await session.execute(
                    update(User)
                    .where(User.id == active_user.id)
                    .values(is_active=True, role=UserRole.VIEWER.value)
                )
                await session.commit()

            assert (
                await client.get(
                    "/api/v1/documents",
                    headers={"Authorization": f"Bearer {access4}"},
                )
            ).status_code == 200
            assert (
                await client.get(
                    "/api/v1/metrics/summary",
                    headers={"Authorization": f"Bearer {access4}"},
                )
            ).status_code == 403
    finally:
        await close_redis_client(redis_client)


async def test_rbac_enforcement_matrix_across_protected_endpoints(
    test_settings: Settings,
    session_factory: async_sessionmaker[AsyncSession],
) -> None:
    """Verify viewer < operator < reviewer < admin permissions across all REST endpoints."""
    cfg = _make_auth_settings(test_settings)
    redis_client = fakeredis.aioredis.FakeRedis(decode_responses=True)
    app = create_app(
        settings=cfg,
        session_factory_override=session_factory,
        redis_override=redis_client,
    )
    app.dependency_overrides[get_settings] = lambda: cfg
    app.dependency_overrides[get_dispatcher] = lambda: FakeJobDispatcher()

    tenant_a = uuid.uuid4()
    async with session_factory() as session:
        auth_svc = AuthService(session=session, settings=cfg, redis=redis_client)
        admin_user = await auth_svc.create_user(
            email="admin@example.com",
            password="Password!123",
            role=UserRole.ADMIN,
            tenant_id=tenant_a,
        )
        reviewer_user = await auth_svc.create_user(
            email="reviewer@example.com",
            password="Password!123",
            role=UserRole.REVIEWER,
            tenant_id=tenant_a,
            manager_id=admin_user.id,
        )
        await auth_svc.create_user(
            email="operator@example.com",
            password="Password!123",
            role=UserRole.OPERATOR,
            tenant_id=tenant_a,
            manager_id=reviewer_user.id,
        )
        await auth_svc.create_user(
            email="viewer@example.com",
            password="Password!123",
            role=UserRole.VIEWER,
            tenant_id=tenant_a,
            manager_id=reviewer_user.id,
        )

    try:
        async with (
            app.router.lifespan_context(app),
            AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as client,
        ):
            tokens = {
                role: (await _login_user(client, f"{role}@example.com", "Password!123"))[
                    "access_token"
                ]
                for role in ("viewer", "operator", "reviewer", "admin")
            }

            def _hdr(role: str) -> dict[str, str]:
                return {"Authorization": f"Bearer {tokens[role]}"}

            pdf_bytes = make_digital_pdf_bytes(
                "INVOICE INV-2026-1002\nDate: 2026-11-18\n"
                "Supplier: Delta Office Supplies Co.\nSubtotal: 500.00\nTax: 50.00\nTotal: 580.00"
            )

            # Viewer cannot upload (403); operator+ can upload (202)
            assert (
                await client.post(
                    "/api/v1/documents/upload",
                    headers=_hdr("viewer"),
                    files={"files": ("v.pdf", pdf_bytes, "application/pdf")},
                )
            ).status_code == 403

            up_resp = await client.post(
                "/api/v1/documents/upload",
                headers=_hdr("operator"),
                files={"files": ("op.pdf", pdf_bytes, "application/pdf")},
            )
            assert up_resp.status_code == 202
            doc_id = up_resp.json()[0]["document_id"]
            job_id = up_resp.json()[0]["job_id"]

            await execute_document_job_async(
                document_id=uuid.UUID(doc_id),
                job_id=uuid.UUID(job_id),
                session_factory=session_factory,
                redis=redis_client,
                settings=cfg,
                llm_client=MockInvoiceLLMClient(),
                embedding_provider=DeterministicHashEmbeddingClient(768),
            )
            detail_resp = await client.get(f"/api/v1/documents/{doc_id}", headers=_hdr("reviewer"))
            detail = detail_resp.json()
            ext_id = detail["extractions"][0]["id"]

            # Viewer cannot inspect another operator's document (IDOR blocked -> 404)
            assert (
                await client.get(f"/api/v1/documents/{doc_id}", headers=_hdr("viewer"))
            ).status_code == 404

            # Viewer can access read/search collection endpoints within their scope
            for read_ep in (
                "/api/v1/documents",
                "/api/v1/extractions",
                "/api/v1/jobs",
                "/api/v1/search?q=Delta&mode=hybrid",
                "/api/v1/auth/me",
            ):
                assert (await client.get(read_ep, headers=_hdr("viewer"))).status_code == 200

            # Viewer and Operator blocked (403) on reviewer+ endpoints
            for blocked_role in ("viewer", "operator"):
                assert (
                    await client.get(
                        f"/api/v1/documents/{doc_id}/audit-logs",
                        headers=_hdr(blocked_role),
                    )
                ).status_code == 403
                assert (
                    await client.get(
                        f"/api/v1/extractions/{ext_id}/history",
                        headers=_hdr(blocked_role),
                    )
                ).status_code == 403
                assert (
                    await client.patch(
                        f"/api/v1/extractions/{ext_id}",
                        headers=_hdr(blocked_role),
                        json={
                            "expected_version": 1,
                            "total": "550.00",
                            "reconcile_after_save": False,
                        },
                    )
                ).status_code == 403
                assert (
                    await client.get("/api/v1/reconciliation", headers=_hdr(blocked_role))
                ).status_code == 403
                assert (
                    await client.post(
                        "/api/v1/reconciliation/run",
                        headers=_hdr(blocked_role),
                        json={"include_pdf_to_pdf": True, "include_pdf_to_spreadsheet": False},
                    )
                ).status_code == 403
                assert (
                    await client.post(
                        f"/api/v1/jobs/{job_id}/reprocess",
                        headers=_hdr(blocked_role),
                    )
                ).status_code == 403
                assert (
                    await client.post(
                        f"/api/v1/documents/{doc_id}/reprocess",
                        headers=_hdr(blocked_role),
                    )
                ).status_code == 403
                assert (
                    await client.get("/api/v1/metrics/summary", headers=_hdr(blocked_role))
                ).status_code == 403
                assert (
                    await client.get(
                        "/api/v1/health?include_workers=true",
                        headers=_hdr(blocked_role),
                    )
                ).status_code == 403

            # Reviewer allowed on audit logs, corrections, reconciliation, reprocess, and metrics
            assert (
                await client.get(f"/api/v1/documents/{doc_id}/audit-logs", headers=_hdr("reviewer"))
            ).status_code == 200
            assert (
                await client.get(f"/api/v1/extractions/{ext_id}/history", headers=_hdr("reviewer"))
            ).status_code == 200
            assert (
                await client.patch(
                    f"/api/v1/extractions/{ext_id}",
                    headers=_hdr("reviewer"),
                    json={"expected_version": 1, "total": "550.00", "reconcile_after_save": False},
                )
            ).status_code == 200
            assert (
                await client.post(
                    "/api/v1/reconciliation/run",
                    headers=_hdr("reviewer"),
                    json={"include_pdf_to_pdf": True, "include_pdf_to_spreadsheet": False},
                )
            ).status_code == 200
            assert (
                await client.get("/api/v1/reconciliation", headers=_hdr("reviewer"))
            ).status_code == 200
            assert (
                await client.post(f"/api/v1/jobs/{job_id}/reprocess", headers=_hdr("reviewer"))
            ).status_code == 202
            assert (
                await client.post(f"/api/v1/documents/{doc_id}/reprocess", headers=_hdr("reviewer"))
            ).status_code == 202
            assert (
                await client.get("/api/v1/metrics/summary", headers=_hdr("reviewer"))
            ).status_code == 200
            assert (
                await client.get("/api/v1/health?include_workers=true", headers=_hdr("reviewer"))
            ).status_code == 200

            # Only Admin can DELETE documents (viewer, operator, and reviewer get 403)
            for non_admin in ("viewer", "operator", "reviewer"):
                assert (
                    await client.delete(f"/api/v1/documents/{doc_id}", headers=_hdr(non_admin))
                ).status_code == 403

            assert (
                await client.delete(f"/api/v1/documents/{doc_id}", headers=_hdr("admin"))
            ).status_code == 204
    finally:
        await close_redis_client(redis_client)


def test_user_hierarchy_and_tenant_boundaries() -> None:
    """Verify assert_hierarchy_access allows self/subordinates/tenant-admin and blocks peers."""
    tenant_a = uuid.uuid4()
    tenant_b = uuid.uuid4()
    admin_a_id = uuid.uuid4()
    manager_id = uuid.uuid4()
    sub_id = uuid.uuid4()
    peer_id = uuid.uuid4()

    manager = AuthPrincipal(
        subject=str(manager_id),
        method="jwt",
        user_id=manager_id,
        role=UserRole.REVIEWER,
        tenant_id=tenant_a,
    )
    admin_a = AuthPrincipal(
        subject=str(admin_a_id),
        method="jwt",
        user_id=admin_a_id,
        role=UserRole.ADMIN,
        tenant_id=tenant_a,
    )
    subordinate = AuthPrincipal(
        subject=str(sub_id),
        method="jwt",
        user_id=sub_id,
        role=UserRole.OPERATOR,
        tenant_id=tenant_a,
        manager_id=manager_id,
    )

    # Manager can access self and direct subordinate in same tenant
    assert_hierarchy_access(
        manager,
        target_user_id=manager_id,
        target_manager_id=admin_a_id,
        target_tenant_id=tenant_a,
    )
    assert_hierarchy_access(
        manager,
        target_user_id=sub_id,
        target_manager_id=manager_id,
        target_tenant_id=tenant_a,
    )
    # Manager cannot access subordinate in another tenant or non-subordinate peer
    with pytest.raises(HTTPException) as exc_cross_tenant:
        assert_hierarchy_access(
            manager,
            target_user_id=sub_id,
            target_manager_id=manager_id,
            target_tenant_id=tenant_b,
        )
    assert exc_cross_tenant.value.status_code == 403

    with pytest.raises(HTTPException) as exc_peer:
        assert_hierarchy_access(
            manager,
            target_user_id=peer_id,
            target_manager_id=admin_a_id,
            target_tenant_id=tenant_a,
        )
    assert exc_peer.value.status_code == 403

    # Subordinate cannot access manager or peer
    with pytest.raises(HTTPException) as exc_upward:
        assert_hierarchy_access(
            subordinate,
            target_user_id=manager_id,
            target_manager_id=admin_a_id,
            target_tenant_id=tenant_a,
        )
    assert exc_upward.value.status_code == 403

    # Tenant-scoped admin can access tenant_a users, not tenant_b
    assert_hierarchy_access(
        admin_a,
        target_user_id=sub_id,
        target_manager_id=manager_id,
        target_tenant_id=tenant_a,
    )
    with pytest.raises(HTTPException) as exc_admin_tenant:
        assert_hierarchy_access(
            admin_a,
            target_user_id=sub_id,
            target_manager_id=manager_id,
            target_tenant_id=tenant_b,
        )
    assert exc_admin_tenant.value.status_code == 403
