"""Runtime configuration from environment variables (12-factor). Secrets never have defaults."""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

VERSION = "0.1.0"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    environment: str = "development"
    # Postgres in production (Supabase pooled URL, port 6543). Unset -> local SQLite file.
    database_url: str = "sqlite:///./var/restock.db"
    # Optional direct/session connection for migrations; falls back to database_url.
    migration_database_url: str | None = None
    run_migrations_on_start: bool = True

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,https://salimkt.github.io"
    trust_proxy: bool = True

    worker_enabled: bool = True
    worker_poll_seconds: float = 1.0
    job_lease_seconds: int = 120
    job_max_attempts: int = 3
    job_backoff_base_seconds: float = 5.0
    job_backoff_cap_seconds: float = 300.0

    max_upload_mb: float = 10.0
    retention_plans: int = 10
    retention_datasets: int = 10
    rate_workspace_per_minute: int = 5
    rate_upload_per_minute: int = 20
    log_level: str = "INFO"
    db_pool_size: int = Field(default=5, ge=1, le=50)

    @field_validator("database_url", mode="before")
    @classmethod
    def _blank_database_url(cls, v: object) -> object:
        # An env var that exists but is empty (e.g. an unset Render secret) means "use the local default".
        return "sqlite:///./var/restock.db" if v is None or (isinstance(v, str) and not v.strip()) else v

    @field_validator("migration_database_url", mode="before")
    @classmethod
    def _blank_migration_url(cls, v: object) -> object:
        return None if isinstance(v, str) and not v.strip() else v

    @property
    def cors_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @property
    def max_upload_bytes(self) -> int:
        return int(self.max_upload_mb * 1024 * 1024)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
