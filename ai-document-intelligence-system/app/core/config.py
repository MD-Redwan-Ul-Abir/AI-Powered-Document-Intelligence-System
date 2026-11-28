"""Centralized Pydantic BaseSettings driven by environment variables."""

from __future__ import annotations

import ipaddress
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import AliasChoices, Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PROJECT_ROOT = Path(__file__).resolve().parents[2]
_PLACEHOLDER_MARKERS: tuple[str, ...] = (
    "change-me",
    "changeme",
    "paste-your-",
    "your-api-key",
    "replace-me",
    "example",
)


def _is_weak_or_placeholder(value: str | None) -> bool:
    """Return True when a secret/key is blank or uses a template placeholder."""
    if not value:
        return True
    normalized = value.strip().lower()
    if not normalized:
        return True
    return any(marker in normalized for marker in _PLACEHOLDER_MARKERS)


class Settings(BaseSettings):
    """Typed application settings loaded from environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=str(_PROJECT_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "AI Document Intelligence System"
    app_version: str = "1.0.0"
    environment: str = "development"
    debug: bool = False
    log_level: str = "INFO"
    api_v1_prefix: str = "/api/v1"
    cors_allowed_origins: str = "http://localhost:3000"

    # Security & Rate Limiting
    auth_enabled: bool = False
    api_key: str | None = None
    jwt_secret_key: str = "change-me-in-production"
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 30
    jwt_refresh_token_expire_days: int = 7
    password_reset_expire_minutes: int = Field(default=15, ge=5, le=1440)
    password_reset_expose_dev_token: bool = False
    rate_limit_enabled: bool = True
    rate_limit_requests_per_minute: int = 120
    trusted_proxy_ips: str = ""

    # PostgreSQL + pgvector
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "doc_intelligence"
    postgres_user: str = "postgres"
    postgres_password: str = "change-me-in-production"
    database_url_override: str | None = Field(
        default=None,
        validation_alias=AliasChoices("DATABASE_URL", "database_url_override"),
    )
    db_pool_size: int = 20
    db_max_overflow: int = 10
    db_pool_pre_ping: bool = True
    db_pool_recycle_seconds: int = 1800
    db_echo: bool = False

    # Redis & Celery
    redis_url: str = "redis://localhost:6379/0"
    redis_cache_ttl_seconds: int = 300
    redis_lock_ttl_seconds: int = 600
    celery_broker_url_override: str | None = Field(
        default=None,
        validation_alias=AliasChoices("CELERY_BROKER_URL", "celery_broker_url_override"),
    )
    celery_result_backend_override: str | None = Field(
        default=None,
        validation_alias=AliasChoices("CELERY_RESULT_BACKEND", "celery_result_backend_override"),
    )
    heavy_pdf_size_threshold_bytes: int = 5 * 1024 * 1024  # 5 MB

    # Storage & Ingestion
    storage_backend: str = "local"
    storage_local_path: Path = Path("./storage/uploads")
    upload_chunk_size_bytes: int = 1_048_576  # 1 MB streaming chunks
    max_file_size_bytes: int = 262_144_000  # 250 MB
    max_upload_batch_files: int = 20

    # Pipeline & AI Engine
    gemini_api_key: str | None = None
    openai_api_key: str | None = None
    llm_model_name: str = "gemini-4-hydrogen"
    llm_fallback_model_name: str | None = "gemini-3.5-flash-lite"
    llm_temperature: float = 0.0
    llm_timeout_seconds: float = 30.0
    llm_max_retries: int = 5
    embedding_model_name: str = "gemini-embedding-001"
    embedding_dimension: int = 768
    min_digital_text_chars: int = 40
    ocr_dpi: int = 200
    min_ocr_confidence: float = 75.0

    @property
    def database_url(self) -> str:
        """Return async SQLAlchemy database URL."""
        if self.database_url_override:
            return self.database_url_override
        return (
            f"postgresql+asyncpg://{self.postgres_user}:{self.postgres_password}"
            f"@{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )

    @property
    def sync_database_url(self) -> str:
        """Return synchronous SQLAlchemy URL for Alembic fallback if needed."""
        return self.database_url.replace("+asyncpg", "").replace("+aiosqlite", "")

    @property
    def celery_broker_url(self) -> str:
        """Return Celery broker URL defaulting to redis_url."""
        return self.celery_broker_url_override or self.redis_url

    @property
    def celery_result_backend(self) -> str:
        """Return Celery result backend URL defaulting to redis_url."""
        return self.celery_result_backend_override or self.redis_url

    @property
    def is_production(self) -> bool:
        """Return True when running in a production environment."""
        return self.environment.strip().lower() in {"production", "prod"}

    @property
    def trusted_proxy_list(self) -> list[str]:
        """Parse comma-separated trusted proxy IP/CIDR entries."""
        return [entry.strip() for entry in self.trusted_proxy_ips.split(",") if entry.strip()]

    @property
    def cors_origins_list(self) -> list[str]:
        """Parse comma-separated CORS allowed origins."""
        return [origin.strip() for origin in self.cors_allowed_origins.split(",") if origin.strip()]

    def validate_production_security(self) -> None:
        """Fail fast on insecure defaults or missing secrets when environment is production."""
        for entry in self.trusted_proxy_list:
            try:
                ipaddress.ip_network(entry, strict=False)
            except ValueError as exc:
                raise ValueError(f"Invalid TRUSTED_PROXY_IPS entry '{entry}': {exc}") from exc

        if not self.is_production:
            return

        violations: list[str] = []
        if not self.auth_enabled:
            violations.append("AUTH_ENABLED must be true in production.")
        if self.debug:
            violations.append("DEBUG must be false in production.")

        jwt_secret = self.jwt_secret_key.strip()
        if _is_weak_or_placeholder(jwt_secret) or len(jwt_secret) < 32:
            violations.append(
                "JWT_SECRET_KEY must be set to a strong non-default secret "
                "(>= 32 chars) in production."
            )

        api_key = (self.api_key or "").strip()
        if _is_weak_or_placeholder(api_key) or len(api_key) < 16:
            violations.append(
                "API_KEY must be set to a strong non-default secret (>= 16 chars) in production."
            )

        if self.database_url_override:
            if "change-me" in self.database_url_override.lower():
                violations.append(
                    "DATABASE_URL must not contain default credentials in production."
                )
        elif (
            _is_weak_or_placeholder(self.postgres_password)
            or len(self.postgres_password.strip()) < 12
        ):
            violations.append(
                "POSTGRES_PASSWORD must be a strong non-default password "
                "(>= 12 chars) in production."
            )

        has_llm_key = (not _is_weak_or_placeholder(self.gemini_api_key)) or (
            not _is_weak_or_placeholder(self.openai_api_key)
        )
        if not has_llm_key:
            violations.append(
                "At least one usable GEMINI_API_KEY or OPENAI_API_KEY must be configured "
                "in production."
            )

        if "*" in self.cors_origins_list:
            violations.append(
                "CORS_ALLOWED_ORIGINS cannot include wildcard '*' when credentials are "
                "enabled in production."
            )

        if self.password_reset_expose_dev_token:
            violations.append(
                "PASSWORD_RESET_EXPOSE_DEV_TOKEN must be false in production."
            )

        redis_password = urlsplit(self.redis_url).password
        if _is_weak_or_placeholder(redis_password) or len((redis_password or "").strip()) < 12:
            violations.append(
                "REDIS_URL must include a strong non-default password (>= 12 chars) in production."
            )

        if violations:
            raise ValueError("Production configuration invalid: " + " ".join(violations))

    @model_validator(mode="after")
    def _validate_security_on_load(self) -> Settings:
        """Validate proxy configuration and production security requirements."""
        self.validate_production_security()
        return self


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
