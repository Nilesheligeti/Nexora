"""PostgreSQL connection and transaction management for the Control Plane (`app` schema)."""

from __future__ import annotations

import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

from app.config import ApiSettings
from app.models import APP_SCHEMA


def normalize_async_database_url(url: str) -> str:
    clean = (url or "").strip()
    if clean.startswith("postgresql://"):
        return clean.replace("postgresql://", "postgresql+psycopg://", 1)
    if clean.startswith("postgres://"):
        return clean.replace("postgres://", "postgresql+psycopg://", 1)
    return clean


class DatabaseManager:
    def __init__(self, settings: ApiSettings) -> None:
        self.url = normalize_async_database_url(settings.database_url)
        self.app_schema = settings.postgres_app_schema or APP_SCHEMA
        self.pool_size = settings.db_pool_size
        self.max_overflow = settings.db_max_overflow
        self.connect_timeout_seconds = settings.db_connect_timeout_seconds
        self._engine: AsyncEngine | None = None
        self._session_factory: async_sessionmaker[AsyncSession] | None = None

    @property
    def configured(self) -> bool:
        return bool(self.url)

    @property
    def is_sqlite(self) -> bool:
        return self.url.startswith("sqlite")

    def get_engine(self) -> AsyncEngine | None:
        if not self.configured:
            return None
        if self._engine is None:
            kwargs: dict[str, Any] = {"pool_pre_ping": True}
            if self.is_sqlite:
                # Local file-backed SQLite integration testing only: map `app` schema to default
                # and enforce foreign key constraints on every connection.
                kwargs["execution_options"] = {"schema_translate_map": {APP_SCHEMA: None}}
            else:
                kwargs["pool_size"] = self.pool_size
                kwargs["max_overflow"] = self.max_overflow
                if "psycopg" in self.url:
                    kwargs["connect_args"] = {"connect_timeout": self.connect_timeout_seconds}

            engine = create_async_engine(self.url, **kwargs)
            if self.is_sqlite:
                @event.listens_for(engine.sync_engine, "connect")
                def _enable_sqlite_fks(dbapi_connection, connection_record) -> None:
                    cursor = dbapi_connection.cursor()
                    cursor.execute("PRAGMA foreign_keys=ON")
                    cursor.close()

            self._engine = engine
            self._session_factory = async_sessionmaker(
                self._engine, class_=AsyncSession, expire_on_commit=False
            )
        return self._engine

    def get_session_factory(self) -> async_sessionmaker[AsyncSession]:
        engine = self.get_engine()
        if engine is None or self._session_factory is None:
            raise RuntimeError("DATABASE_URL is not configured.")
        return self._session_factory

    @asynccontextmanager
    async def session_scope(self) -> AsyncIterator[AsyncSession]:
        """Provide a transactional async session (commit on success, rollback on error)."""
        factory = self.get_session_factory()
        async with factory() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    async def ping_status(self) -> dict[str, Any]:
        if not self.configured:
            return {"status": "unconfigured", "schema": self.app_schema, "latency_ms": None}
        started = time.perf_counter()
        try:
            engine = self.get_engine()
            assert engine is not None
            async with engine.connect() as conn:
                await conn.execute(text("SELECT 1"))
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            return {"status": "ok", "schema": self.app_schema, "latency_ms": latency_ms}
        except Exception as exc:
            return {
                "status": "unreachable",
                "schema": self.app_schema,
                "latency_ms": None,
                "error": type(exc).__name__,
            }

    async def dispose(self) -> None:
        if self._engine is not None:
            await self._engine.dispose()
            self._engine = None
            self._session_factory = None
