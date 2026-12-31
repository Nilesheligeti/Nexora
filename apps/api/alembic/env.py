"""Alembic migration environment targeting the `app` schema in PostgreSQL."""

from __future__ import annotations

import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool, text
from sqlalchemy.ext.asyncio import async_engine_from_config

from app.config import get_settings
from app.db import normalize_async_database_url
from app.models import APP_SCHEMA, Base

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = get_settings()
configured_url = config.get_main_option("sqlalchemy.url") or normalize_async_database_url(
    settings.database_url
)
if configured_url:
    config.set_main_option("sqlalchemy.url", configured_url)

target_metadata = Base.metadata


def _is_sqlite(url: str | None) -> bool:
    return bool(url and url.startswith("sqlite"))


def run_migrations_offline() -> None:
    url = config.get_main_option("sqlalchemy.url") or "postgresql+psycopg://localhost/agentforge"
    sqlite = _is_sqlite(url)
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table_schema=None if sqlite else APP_SCHEMA,
        include_schemas=not sqlite,
        compare_type=True,
    )
    with context.begin_transaction():
        if not sqlite:
            context.execute(f"CREATE SCHEMA IF NOT EXISTS {APP_SCHEMA}")
        context.run_migrations()


def do_run_migrations(connection) -> None:
    sqlite = connection.dialect.name == "sqlite"
    if sqlite:
        connection = connection.execution_options(schema_translate_map={APP_SCHEMA: None})
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        version_table_schema=None if sqlite else APP_SCHEMA,
        include_schemas=not sqlite,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        if connection.dialect.name != "sqlite":
            # Ensure target schema exists BEFORE Alembic tries to create `app.alembic_version`.
            await connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {APP_SCHEMA}"))
            await connection.commit()
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    asyncio.run(run_migrations_online())
