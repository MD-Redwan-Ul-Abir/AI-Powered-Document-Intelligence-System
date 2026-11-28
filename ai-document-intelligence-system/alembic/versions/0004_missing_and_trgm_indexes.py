"""Add missing ORM column indexes, pagination indexes, and pg_trgm GIN search indexes."""

from __future__ import annotations

from typing import TYPE_CHECKING

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "0004_missing_and_trgm_indexes"
down_revision: str | None = "0003_tenant_isolation_and_soft_deletes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_BTREE_INDEXES: tuple[tuple[str, str, list[str]], ...] = (
    ("ix_documents_created_at", "documents", ["created_at"]),
    ("ix_processing_jobs_celery_task_id", "processing_jobs", ["celery_task_id"]),
    ("ix_processing_jobs_created_at", "processing_jobs", ["created_at"]),
    ("ix_extraction_records_document_id", "extraction_records", ["document_id"]),
    ("ix_extraction_records_invoice_date", "extraction_records", ["invoice_date"]),
    ("ix_extraction_records_needs_manual_review", "extraction_records", ["needs_manual_review"]),
    ("ix_extraction_records_created_at", "extraction_records", ["created_at"]),
    ("ix_validation_issue_records_extraction_id", "validation_issue_records", ["extraction_id"]),
    ("ix_validation_issue_records_rule_code", "validation_issue_records", ["rule_code"]),
    ("ix_reconciliation_records_run_id", "reconciliation_records", ["run_id"]),
    (
        "ix_reconciliation_records_source_document_id",
        "reconciliation_records",
        ["source_document_id"],
    ),
    (
        "ix_reconciliation_records_target_document_id",
        "reconciliation_records",
        ["target_document_id"],
    ),
    ("ix_reconciliation_records_status", "reconciliation_records", ["status"]),
    (
        "ix_reconciliation_records_needs_manual_review",
        "reconciliation_records",
        ["needs_manual_review"],
    ),
    ("ix_reconciliation_records_created_at", "reconciliation_records", ["created_at"]),
    ("ix_audit_logs_document_id", "audit_logs", ["document_id"]),
)


def upgrade() -> None:
    """Create missing single-column/pagination indexes and PostgreSQL trigram GIN indexes."""
    bind = op.get_bind()
    for index_name, table_name, columns in _BTREE_INDEXES:
        op.create_index(index_name, table_name, columns)

    if bind.dialect.name == "postgresql":
        op.create_index(
            "ix_extraction_records_supplier_trgm",
            "extraction_records",
            ["supplier_name"],
            postgresql_using="gin",
            postgresql_ops={"supplier_name": "gin_trgm_ops"},
        )
        op.create_index(
            "ix_extraction_records_invnum_trgm",
            "extraction_records",
            ["invoice_number"],
            postgresql_using="gin",
            postgresql_ops={"invoice_number": "gin_trgm_ops"},
        )
        op.create_index(
            "ix_documents_raw_text_trgm",
            "documents",
            ["raw_text"],
            postgresql_using="gin",
            postgresql_ops={"raw_text": "gin_trgm_ops"},
        )


def downgrade() -> None:
    """Drop trigram GIN indexes and added B-tree indexes."""
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.drop_index("ix_documents_raw_text_trgm", table_name="documents")
        op.drop_index("ix_extraction_records_invnum_trgm", table_name="extraction_records")
        op.drop_index("ix_extraction_records_supplier_trgm", table_name="extraction_records")

    for index_name, table_name, _columns in reversed(_BTREE_INDEXES):
        op.drop_index(index_name, table_name=table_name)
