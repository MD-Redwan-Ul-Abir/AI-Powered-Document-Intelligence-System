"""Add registration_id, phone_number, and email verification status columns to users."""

from __future__ import annotations

from typing import TYPE_CHECKING

import sqlalchemy as sa

from alembic import op

if TYPE_CHECKING:
    from collections.abc import Sequence

revision: str = "0005_user_registration_fields"
down_revision: str | None = "0004_missing_and_trgm_indexes"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add registration_id, phone_number, and email verification placeholder columns."""
    op.add_column("users", sa.Column("registration_id", sa.String(length=32), nullable=True))
    op.add_column("users", sa.Column("phone_number", sa.String(length=32), nullable=True))
    op.add_column(
        "users",
        sa.Column(
            "is_email_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
    )
    op.add_column(
        "users",
        sa.Column("email_verified_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_users_registration_id", "users", ["registration_id"], unique=True)
    op.create_index("ix_users_phone_number", "users", ["phone_number"], unique=True)


def downgrade() -> None:
    """Remove registration_id, phone_number, and email verification columns from users."""
    op.drop_index("ix_users_phone_number", table_name="users")
    op.drop_index("ix_users_registration_id", table_name="users")
    op.drop_column("users", "email_verified_at")
    op.drop_column("users", "is_email_verified")
    op.drop_column("users", "phone_number")
    op.drop_column("users", "registration_id")
