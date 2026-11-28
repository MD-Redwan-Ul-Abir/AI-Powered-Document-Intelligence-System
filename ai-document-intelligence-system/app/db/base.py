"""SQLAlchemy 2.0 DeclarativeBase, mixins, and PostgreSQL/portable column types."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import JSON, DateTime, Text, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.types import TypeDecorator, TypeEngine

if TYPE_CHECKING:
    from sqlalchemy.engine import Dialect


def _utc_now() -> datetime:
    """Return timezone-aware UTC timestamp."""
    return datetime.now(UTC)


FlexibleJSON = JSON().with_variant(JSONB(), "postgresql")
FlexibleTSVector = Text().with_variant(TSVECTOR(), "postgresql")


class EmbeddingVector(TypeDecorator[list[float]]):
    """Dialect-aware embedding column: pgvector Vector(N) on Postgres, JSON elsewhere."""

    impl = JSON
    cache_ok = True

    def __init__(self, dimensions: int = 768) -> None:
        """Store vector dimensionality for PostgreSQL Vector type."""
        super().__init__()
        self._dimensions = dimensions

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        """Use native pgvector Vector on PostgreSQL and JSON on test dialects."""
        if dialect.name == "postgresql":
            return dialect.type_descriptor(Vector(self._dimensions))
        return dialect.type_descriptor(JSON())

    def process_bind_param(self, value: list[float] | None, dialect: Dialect) -> Any:
        """Convert float list into dialect-compatible representation."""
        if value is None:
            return None
        return [float(v) for v in value]

    def process_result_value(self, value: Any, dialect: Dialect) -> list[float] | None:
        """Normalize returned vector/array into a Python list of floats."""
        if value is None:
            return None
        return [float(v) for v in value]


class Base(DeclarativeBase):
    """Base class for all SQLAlchemy ORM models."""


class UUIDPrimaryKeyMixin:
    """Provides a UUID primary key column."""

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        primary_key=True,
        default=uuid.uuid4,
    )


class TimestampMixin:
    """Provides UTC created_at and updated_at timestamp columns."""

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
        server_default=func.now(),
        nullable=False,
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=_utc_now,
        onupdate=_utc_now,
        server_default=func.now(),
        nullable=False,
    )
