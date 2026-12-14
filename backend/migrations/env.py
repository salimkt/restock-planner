"""Alembic environment: URL from app settings; Postgres runs under an advisory lock."""

from __future__ import annotations

from alembic import context
from sqlalchemy import text

from app.config import get_settings
from app.db import make_engine, normalize_url
from app.models import Base

target_metadata = Base.metadata
MIGRATION_LOCK_ID = 727_001  # arbitrary constant shared by all instances


def _url() -> str:
    configured = context.config.attributes.get("url")
    if configured:
        return str(configured)
    s = get_settings()
    return normalize_url(s.migration_database_url or s.database_url)


def run_migrations_offline() -> None:
    context.configure(url=_url(), target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = context.config.attributes.get("connection")
    if connectable is not None:
        context.configure(connection=connectable, target_metadata=target_metadata, render_as_batch=True)
        with context.begin_transaction():
            context.run_migrations()
        return
    engine = make_engine(_url(), pool_size=1)
    with engine.connect() as connection:
        context.configure(
            connection=connection, target_metadata=target_metadata, render_as_batch=connection.dialect.name == "sqlite"
        )
        with context.begin_transaction():
            if connection.dialect.name == "postgresql":
                # Transaction-scoped lock: works through PgBouncer/Supavisor transaction pooling too.
                connection.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": MIGRATION_LOCK_ID})
            context.run_migrations()
    engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
