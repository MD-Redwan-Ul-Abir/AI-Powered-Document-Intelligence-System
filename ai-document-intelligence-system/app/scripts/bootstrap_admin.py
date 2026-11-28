"""Idempotent CLI to bootstrap or promote an initial Admin user account."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import os
import sys
import uuid
from typing import TYPE_CHECKING

from app.core.config import Settings, get_settings
from app.db.models import UserRole
from app.db.session import create_async_engine_from_settings, create_session_factory
from app.repositories.audit_repo import SecurityAuditLogRepository
from app.repositories.user_repo import UserRepository
from app.services.auth_service import AuthService

if TYPE_CHECKING:
    from pathlib import Path  # noqa: F401


async def bootstrap_admin_user(
    *,
    email: str,
    password: str | None = None,
    full_name: str = "System Administrator",
    phone_number: str | None = None,
    tenant_id: uuid.UUID | None = None,
    promote_existing: bool = False,
    settings: Settings | None = None,
) -> tuple[str, uuid.UUID]:
    """Create a new admin user or optionally promote an existing account cleanly."""
    cfg = settings or get_settings()
    engine = create_async_engine_from_settings(cfg)
    session_factory = create_session_factory(engine)
    normalized_email = email.strip().lower()

    try:
        async with session_factory() as session:
            user_repo = UserRepository(session)
            audit_repo = SecurityAuditLogRepository(session)
            existing = await user_repo.get_by_email(normalized_email)
            if existing is not None:
                if existing.deleted_at is not None:
                    raise ValueError(
                        f"Account '{normalized_email}' is soft-deleted and cannot be promoted."
                    )
                if existing.role == UserRole.ADMIN.value and existing.is_active:
                    return ("already_admin", existing.id)
                if not promote_existing:
                    raise ValueError(
                        f"Account '{normalized_email}' already exists with role "
                        f"'{existing.role}'. Pass --promote to upgrade it to admin."
                    )
                old_role = existing.role
                await user_repo.update_role(existing.id, role=UserRole.ADMIN)
                if not existing.is_active:
                    await user_repo.update_status(existing.id, is_active=True)
                await audit_repo.append(
                    action="bootstrap.admin_promoted",
                    actor="cli_bootstrap",
                    target_user_id=existing.id,
                    tenant_id=existing.tenant_id,
                    details={"old_role": old_role, "new_role": UserRole.ADMIN.value},
                )
                await session.commit()
                return ("promoted", existing.id)

            if not password or len(password) < 8:
                raise ValueError("Password of at least 8 characters is required for new admin.")
            if not any(ch.isalpha() for ch in password) or not any(ch.isdigit() for ch in password):
                raise ValueError("Password must include at least one letter and one number.")

            auth_service = AuthService(session=session, settings=cfg, redis=None)
            created = await auth_service.create_user(
                email=normalized_email,
                password=password,
                role=UserRole.ADMIN,
                full_name=full_name,
                phone_number=phone_number,
                tenant_id=tenant_id,
                is_active=True,
                is_email_verified=True,
            )
            await audit_repo.append(
                action="bootstrap.admin_created",
                actor="cli_bootstrap",
                target_user_id=created.id,
                tenant_id=created.tenant_id,
                details={"email": created.email, "role": created.role},
            )
            await session.commit()
            return ("created", created.id)
    finally:
        await engine.dispose()


def _build_parser() -> argparse.ArgumentParser:
    """Build CLI argument parser for initial admin seeding."""
    parser = argparse.ArgumentParser(
        description="Bootstrap an initial admin account in PostgreSQL.",
    )
    parser.add_argument("--email", required=True, help="Admin email address.")
    parser.add_argument(
        "--password",
        default=None,
        help="Admin password (or set ADMIN_BOOTSTRAP_PASSWORD env var / interactive prompt).",
    )
    parser.add_argument("--full-name", default="System Administrator", help="Admin display name.")
    parser.add_argument("--phone-number", default=None, help="Optional unique phone number.")
    parser.add_argument("--tenant-id", default=None, help="Optional tenant UUID scope.")
    parser.add_argument(
        "--promote",
        action="store_true",
        help="Promote an existing non-admin account cleanly to admin.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """Run bootstrap admin CLI entry point."""
    args = _build_parser().parse_args(argv)
    password = args.password or os.environ.get("ADMIN_BOOTSTRAP_PASSWORD")
    if not password and not args.promote:
        password = getpass.getpass("Admin password (min 8 chars, letters + numbers): ")

    tenant_uuid = uuid.UUID(args.tenant_id) if args.tenant_id else None
    outcome, user_id = asyncio.run(
        bootstrap_admin_user(
            email=args.email,
            password=password,
            full_name=args.full_name,
            phone_number=args.phone_number,
            tenant_id=tenant_uuid,
            promote_existing=args.promote,
        )
    )
    sys.stdout.write(f"Admin bootstrap {outcome}: user_id={user_id}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
