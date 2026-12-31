"""Single shared Redis client with short timeouts and exponential-backoff circuit breaker.

Improves on CiteRight's sticky `_redis_disabled` flag by automatically re-probing after
a cooldown period instead of permanently disabling caching for the process lifetime.
"""

from __future__ import annotations

import logging
import time
from typing import Any

logger = logging.getLogger(__name__)


class ResilientRedisClient:
    def __init__(
        self,
        url: str,
        *,
        enabled: bool = True,
        connect_timeout_seconds: float = 1.5,
        socket_timeout_seconds: float = 1.0,
        circuit_reset_seconds: float = 30.0,
    ) -> None:
        self.url = (url or "").strip()
        self.enabled = bool(enabled and self.url)
        self.connect_timeout_seconds = max(0.2, float(connect_timeout_seconds))
        self.socket_timeout_seconds = max(0.2, float(socket_timeout_seconds))
        self.circuit_reset_seconds = max(1.0, float(circuit_reset_seconds))
        self._client: Any = None
        self._open_until: float = 0.0
        self._failure_count: int = 0

    def _is_circuit_open(self) -> bool:
        return time.monotonic() < self._open_until

    def _record_failure(self, exc: Exception) -> None:
        self._failure_count += 1
        backoff = min(self.circuit_reset_seconds * (2 ** min(self._failure_count - 1, 3)), 300.0)
        self._open_until = time.monotonic() + backoff
        self._client = None
        logger.warning(
            "Redis unavailable; circuit open for %.1fs (%s)",
            backoff,
            type(exc).__name__,
        )

    def _record_success(self) -> None:
        self._failure_count = 0
        self._open_until = 0.0

    def get_client(self):
        if not self.enabled or self._is_circuit_open():
            return None
        if self._client is not None:
            return self._client
        try:
            import redis

            client = redis.Redis.from_url(
                self.url,
                decode_responses=True,
                socket_connect_timeout=self.connect_timeout_seconds,
                socket_timeout=self.socket_timeout_seconds,
            )
            client.ping()
            self._client = client
            self._record_success()
            return client
        except Exception as exc:
            self._record_failure(exc)
            return None

    def ping_status(self) -> dict[str, Any]:
        if not self.enabled:
            return {"status": "disabled", "latency_ms": None}
        if self._is_circuit_open():
            return {"status": "circuit_open", "latency_ms": None}
        started = time.perf_counter()
        client = self.get_client()
        if client is None:
            return {"status": "unreachable", "latency_ms": None}
        try:
            ok = bool(client.ping())
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            if ok:
                self._record_success()
                return {"status": "ok", "latency_ms": latency_ms}
            return {"status": "unreachable", "latency_ms": latency_ms}
        except Exception as exc:
            self._record_failure(exc)
            return {"status": "unreachable", "latency_ms": None, "error": type(exc).__name__}

    def close(self) -> None:
        if self._client is not None:
            try:
                self._client.close()
            except Exception:
                pass
            self._client = None
