"""Add owner_id, tenant_id, deleted_at soft deletes, scoped sha256, and audit FK protection."""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "0003_tenant_isolation_and_soft_deletes"
down_revision: str | None = "0002_user_sessions_and_rbac"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add ownership/tenant isolation columns, soft-delete timestamps, and RESTRICT audit FK."""
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    op.add_column("documents", sa.Column("owner_id", sa.Uuid(), nullable=True))
    op.add_column("documents", sa.Column("tenant_id", sa.Uuid(), nullable=True))
    op.add_column("documents", sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True))

    op.drop_index("ix_documents_sha256_hash", table_name="documents")
    if is_postgres:
        op.execute("ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_sha256_hash_key")
    else:
        with op.batch_alter_table("documents", recreate="always") as batch_op:
            batch_op.alter_column("sha256_hash", existing_type=sa.String(length=64), nullable=False)

    op.create_index("ix_documents_sha256_hash", "documents", ["sha256_hash"], unique=False)
    op.create_index("ix_documents_owner_id", "documents", ["owner_id"])
    op.create_index("ix_documents_tenant_id", "documents", ["tenant_id"])
    op.create_index("ix_documents_deleted_at", "documents", ["deleted_at"])
    op.create_index(
        "ix_documents_scope_sha256",
        "documents",
        ["tenant_id", "owner_id", "sha256_hash"],
    )
    op.create_index("ix_documents_tenant_deleted", "documents", ["tenant_id", "deleted_at"])
    op.create_index(
        "uq_documents_active_tenant_owner_sha",
        "documents",
        ["tenant_id", "owner_id", "sha256_hash"],
        unique=True,
        postgresql_where=sa.text(
            "deleted_at IS NULL AND tenant_id IS NOT NULL AND owner_id IS NOT NULL"
        ),
        sqlite_where=sa.text(
            "deleted_at IS NULL AND tenant_id IS NOT NULL AND owner_id IS NOT NULL"
        ),
    )
    op.create_index(
        "uq_documents_active_owner_only_sha",
        "documents",
        ["owner_id", "sha256_hash"],
        unique=True,
        postgresql_where=sa.text(
            "deleted_at IS NULL AND tenant_id IS NULL AND owner_id IS NOT NULL"
        ),
        sqlite_where=sa.text("deleted_at IS NULL AND tenant_id IS NULL AND owner_id IS NOT NULL"),
    )
    op.create_index(
        "uq_documents_active_global_sha",
        "documents",
        ["sha256_hash"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND tenant_id IS NULL AND owner_id IS NULL"),
        sqlite_where=sa.text("deleted_at IS NULL AND tenant_id IS NULL AND owner_id IS NULL"),
    )

    for table_name in (
        "processing_jobs",
        "extraction_records",
        "reconciliation_records",
    ):
        op.add_column(table_name, sa.Column("owner_id", sa.Uuid(), nullable=True))
        op.add_column(table_name, sa.Column("tenant_id", sa.Uuid(), nullable=True))
        op.add_column(
            table_name,
            sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        )
        op.create_index(f"ix_{table_name}_owner_id", table_name, ["owner_id"])
        op.create_index(f"ix_{table_name}_tenant_id", table_name, ["tenant_id"])
        op.create_index(f"ix_{table_name}_deleted_at", table_name, ["deleted_at"])

    op.add_column(
        "validation_issue_records",
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_validation_issue_records_deleted_at",
        "validation_issue_records",
        ["deleted_at"],
    )

    if is_postgres:
        op.add_column("audit_logs", sa.Column("owner_id", sa.Uuid(), nullable=True))
        op.add_column("audit_logs", sa.Column("tenant_id", sa.Uuid(), nullable=True))
        op.drop_constraint("audit_logs_document_id_fkey", "audit_logs", type_="foreignkey")
        op.create_foreign_key(
            "audit_logs_document_id_fkey",
            "audit_logs",
            "documents",
            ["document_id"],
            ["id"],
            ondelete="RESTRICT",
        )
    else:
        with op.batch_alter_table("audit_logs", recreate="always") as batch_op:
            batch_op.add_column(sa.Column("owner_id", sa.Uuid(), nullable=True))
            batch_op.add_column(sa.Column("tenant_id", sa.Uuid(), nullable=True))
            batch_op.create_foreign_key(
                "audit_logs_document_id_fkey",
                "documents",
                ["document_id"],
                ["id"],
                ondelete="RESTRICT",
            )
    op.create_index("ix_audit_logs_owner_id", "audit_logs", ["owner_id"])
    op.create_index("ix_audit_logs_tenant_id", "audit_logs", ["tenant_id"])


def downgrade() -> None:
    """Revert ownership/tenant columns, soft-delete columns, and restore initial audit FK."""
    bind = op.get_bind()
    is_postgres = bind.dialect.name == "postgresql"

    op.drop_index("ix_audit_logs_tenant_id", table_name="audit_logs")
    op.drop_index("ix_audit_logs_owner_id", table_name="audit_logs")
    if is_postgres:
        op.drop_constraint("audit_logs_document_id_fkey", "audit_logs", type_="foreignkey")
        op.create_foreign_key(
            "audit_logs_document_id_fkey",
            "audit_logs",
            "documents",
            ["document_id"],
            ["id"],
            ondelete="CASCADE",
        )
        op.drop_column("audit_logs", "tenant_id")
        op.drop_column("audit_logs", "owner_id")
    else:
        with op.batch_alter_table("audit_logs", recreate="always") as batch_op:
            batch_op.create_foreign_key(
                "audit_logs_document_id_fkey",
                "documents",
                ["document_id"],
                ["id"],
                ondelete="CASCADE",
            )
            batch_op.drop_column("tenant_id")
            batch_op.drop_column("owner_id")

    op.drop_index("ix_validation_issue_records_deleted_at", table_name="validation_issue_records")
    op.drop_column("validation_issue_records", "deleted_at")

    for table_name in (
        "reconciliation_records",
        "extraction_records",
        "processing_jobs",
    ):
        op.drop_index(f"ix_{table_name}_deleted_at", table_name=table_name)
        op.drop_index(f"ix_{table_name}_tenant_id", table_name=table_name)
        op.drop_index(f"ix_{table_name}_owner_id", table_name=table_name)
        op.drop_column(table_name, "deleted_at")
        op.drop_column(table_name, "tenant_id")
        op.drop_column(table_name, "owner_id")

    for idx_name in (
        "uq_documents_active_global_sha",
        "uq_documents_active_owner_only_sha",
        "uq_documents_active_tenant_owner_sha",
        "ix_documents_tenant_deleted",
        "ix_documents_scope_sha256",
        "ix_documents_deleted_at",
        "ix_documents_tenant_id",
        "ix_documents_owner_id",
        "ix_documents_sha256_hash",
    ):
        op.drop_index(idx_name, table_name="documents")

    op.drop_column("documents", "deleted_at")
    op.drop_column("documents", "tenant_id")
    op.drop_column("documents", "owner_id")
    op.create_index("ix_documents_sha256_hash", "documents", ["sha256_hash"], unique=True)
