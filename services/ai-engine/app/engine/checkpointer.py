"""Persistent LangGraph checkpointer factory (PostgreSQL primary, file-backed SQLite fallback)."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager
from pathlib import Path

from langgraph.checkpoint.memory import MemorySaver

logger = logging.getLogger("agentforge.ai_engine.checkpointer")


def _normalize_pg_url(url: str) -> str:
    clean = (url or "").strip()
    if clean.startswith("postgresql+psycopg://"):
        return clean.replace("postgresql+psycopg://", "postgresql://", 1)
    if clean.startswith("postgres://"):
        return clean.replace("postgres://", "postgresql://", 1)
    return clean


@asynccontextmanager
async def open_checkpointer(
    *,
    database_url: str = "",
    sqlite_path: str = "data/checkpoints/engine_checkpoints.db",
    in_memory: bool = False,
):
    """Yield a durable LangGraph async checkpointer matching the configured backend.

    - PostgreSQL (`AsyncPostgresSaver`) when `database_url` starts with `postgres`.
    - Persistent file-backed SQLite (`AsyncSqliteSaver`) otherwise (survives restarts).
    - `MemorySaver` only when explicitly requested (`in_memory=True` in isolated unit tests).
    """
    if in_memory:
        yield MemorySaver(), "memory"
        return

    pg_url = _normalize_pg_url(database_url)
    if pg_url.startswith("postgresql://"):
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

        async with AsyncPostgresSaver.from_conn_string(pg_url) as saver:
            await saver.setup()
            logger.info("Using AsyncPostgresSaver for LangGraph checkpoints")
            yield saver, "postgres"
        return

    db_file = Path(sqlite_path)
    db_file.parent.mkdir(parents=True, exist_ok=True)
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    async with AsyncSqliteSaver.from_conn_string(str(db_file)) as saver:
        await saver.setup()
        logger.info("Using persistent AsyncSqliteSaver at %s", db_file)
        yield saver, f"sqlite:{db_file}"
