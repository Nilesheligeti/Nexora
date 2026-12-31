"""PostgreSQL connectivity helper for the AI Engine (`langgraph` schema)."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from app.config import EngineSettings


def _normalize_psycopg_url(url: str) -> str:
    clean = (url or "").strip()
    if clean.startswith("postgresql+psycopg://"):
        return clean.replace("postgresql+psycopg://", "postgresql://", 1)
    if clean.startswith("postgres://"):
        return clean.replace("postgres://", "postgresql://", 1)
    return clean


class CheckpointDatabaseStatus:
    def __init__(self, settings: EngineSettings) -> None:
        self.url = _normalize_psycopg_url(settings.database_url)
        self.schema = settings.postgres_langgraph_schema
        self.connect_timeout_seconds = settings.db_connect_timeout_seconds

    @property
    def configured(self) -> bool:
        return bool(self.url)

    def _ping_sync(self) -> dict[str, Any]:
        import psycopg

        started = time.perf_counter()
        with psycopg.connect(self.url, connect_timeout=self.connect_timeout_seconds) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        return {"status": "ok", "schema": self.schema, "latency_ms": latency_ms}

    async def ping_status(self) -> dict[str, Any]:
        if not self.configured:
            return {"status": "unconfigured", "schema": self.schema, "latency_ms": None}
        try:
            return await asyncio.to_thread(self._ping_sync)
        except Exception as exc:
            return {
                "status": "unreachable",
                "schema": self.schema,
                "latency_ms": None,
                "error": type(exc).__name__,
            }
