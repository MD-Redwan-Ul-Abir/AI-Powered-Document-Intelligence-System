"""Add password_reset_tokens, security_audit_logs, and reconciliation_runs tables."""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa

from alembic import op
from app.db.base import FlexibleJSON

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "0006_auth_recon_runs_audit"
down_revision: str | None = "0005_user_registration_fields"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create password reset, immutable security audit, and reconciliation run tables."""
    op.create_table(
        "password_reset_tokens",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("token_hash", sa.String(length=64), nullable=False, unique=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("invalidated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("requested_ip", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_password_reset_tokens_user_id", "password_reset_tokens", ["user_id"])
    op.create_index(
        "ix_password_reset_tokens_token_hash",
        "password_reset_tokens",
        ["token_hash"],
        unique=True,
    )
    op.create_index(
        "ix_password_reset_tokens_expires_at",
        "password_reset_tokens",
        ["expires_at"],
    )
    op.create_index("ix_password_reset_tokens_used_at", "password_reset_tokens", ["used_at"])
    op.create_index(
        "ix_password_reset_tokens_user_expires",
        "password_reset_tokens",
        ["user_id", "expires_at"],
    )

    op.create_table(
        "security_audit_logs",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column(
            "target_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "actor_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("actor", sa.String(length=128), nullable=False, server_default="system"),
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("details", FlexibleJSON, nullable=False),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index(
        "ix_security_audit_logs_target_user_id",
        "security_audit_logs",
        ["target_user_id"],
    )
    op.create_index(
        "ix_security_audit_logs_actor_user_id",
        "security_audit_logs",
        ["actor_user_id"],
    )
    op.create_index("ix_security_audit_logs_tenant_id", "security_audit_logs", ["tenant_id"])
    op.create_index("ix_security_audit_logs_action", "security_audit_logs", ["action"])
    op.create_index(
        "ix_security_audit_logs_tenant_created",
        "security_audit_logs",
        ["tenant_id", "created_at"],
    )
    op.create_index(
        "ix_security_audit_logs_target_created",
        "security_audit_logs",
        ["target_user_id", "created_at"],
    )

    op.create_table(
        "reconciliation_runs",
        sa.Column("id", sa.Uuid(), primary_key=True, nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=True),
        sa.Column("tenant_id", sa.Uuid(), nullable=True),
        sa.Column("triggered_by", sa.String(length=128), nullable=False, server_default="system"),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="running"),
        sa.Column("requested_document_ids", FlexibleJSON, nullable=False),
        sa.Column(
            "include_pdf_to_pdf",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column(
            "include_pdf_to_spreadsheet",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column("total_checked", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("matched_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("mismatch_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("needs_review_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_summary", sa.Text(), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
    )
    op.create_index("ix_reconciliation_runs_owner_id", "reconciliation_runs", ["owner_id"])
    op.create_index("ix_reconciliation_runs_tenant_id", "reconciliation_runs", ["tenant_id"])
    op.create_index("ix_reconciliation_runs_status", "reconciliation_runs", ["status"])
    op.create_index("ix_reconciliation_runs_deleted_at", "reconciliation_runs", ["deleted_at"])
    op.create_index(
        "ix_reconciliation_runs_status_created",
        "reconciliation_runs",
        ["status", "created_at"],
    )
    op.create_index(
        "ix_reconciliation_runs_tenant_deleted",
        "reconciliation_runs",
        ["tenant_id", "deleted_at"],
    )


def downgrade() -> None:
    """Drop reconciliation_runs, security_audit_logs, and password_reset_tokens tables."""
    op.drop_table("reconciliation_runs")
    op.drop_table("security_audit_logs")
    op.drop_table("password_reset_tokens")
