"""Typed HTTP client for Control Plane -> AI Execution Engine communication."""

from __future__ import annotations

import time
from typing import Any

import httpx
from agentforge_common.internal_auth import mint_internal_token
from agentforge_common.logging import get_correlation_id

from app.config import ApiSettings


class AIEngineClient:
    def __init__(self, settings: ApiSettings, *, health_cache_ttl_seconds: float = 8.0) -> None:
        self.base_url = settings.ai_engine_url.rstrip("/")
        self.secret = settings.internal_service_secret
        self.ttl_seconds = settings.internal_jwt_ttl_seconds
        self.timeout_seconds = settings.service_request_timeout_seconds
        self._client: httpx.AsyncClient | None = None
        self._health_cache_ttl = health_cache_ttl_seconds
        self._health_cache: dict[str, Any] | None = None
        self._health_cache_at: float = 0.0

    async def start(self) -> None:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self.timeout_seconds,
                limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
            )

    async def close(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None

    @property
    def http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            self._client = httpx.AsyncClient(
                timeout=self.timeout_seconds,
                limits=httpx.Limits(max_connections=50, max_keepalive_connections=20),
            )
        return self._client

    def _headers(
        self,
        *,
        scopes: tuple[str, ...] = ("health:read",),
        tenant_id: str | None = None,
        user_id: str | None = None,
        run_id: str | None = None,
    ) -> dict[str, str]:
        headers = {"X-Correlation-ID": get_correlation_id()}
        if self.secret:
            token = mint_internal_token(
                self.secret,
                ttl_seconds=self.ttl_seconds,
                tenant_id=tenant_id,
                user_id=user_id,
                run_id=run_id,
                scopes=scopes,
            )
            headers["Authorization"] = f"Bearer {token}"
        return headers

    async def check_health(self, *, use_cache: bool = True) -> dict[str, Any]:
        if not self.secret:
            return {
                "status": "unconfigured_auth",
                "url": self.base_url,
                "latency_ms": None,
                "detail": "INTERNAL_SERVICE_SECRET is not set.",
            }
        now = time.monotonic()
        if use_cache and self._health_cache is not None and (now - self._health_cache_at) < self._health_cache_ttl:
            return self._health_cache
        started = time.perf_counter()
        try:
            probe_timeout = min(self.timeout_seconds, 2.0)
            response = await self.http.get(
                f"{self.base_url}/internal/v1/healthz",
                headers=self._headers(scopes=("health:read",)),
                timeout=probe_timeout,
            )
            latency_ms = round((time.perf_counter() - started) * 1000, 2)
            if response.status_code == 200:
                result = {
                    "status": "ok",
                    "url": self.base_url,
                    "latency_ms": latency_ms,
                    "details": response.json(),
                }
            else:
                result = {
                    "status": "error",
                    "url": self.base_url,
                    "http_status": response.status_code,
                    "latency_ms": latency_ms,
                }
        except Exception as exc:
            result = {
                "status": "unreachable",
                "url": self.base_url,
                "latency_ms": None,
                "error": type(exc).__name__,
            }
        self._health_cache = result
        self._health_cache_at = time.monotonic()
        return result

    async def fetch_capabilities(self) -> dict[str, Any] | None:
        if not self.secret:
            return None
        try:
            response = await self.http.get(
                f"{self.base_url}/internal/v1/capabilities",
                headers=self._headers(scopes=("capabilities:read",)),
                timeout=self.timeout_seconds,
            )
            if response.status_code == 200:
                return response.json()
        except Exception:
            return None
        return None

    async def list_providers(self, *, probe_ollama: bool = True) -> dict[str, Any] | None:
        if not self.secret:
            return None
        try:
            response = await self.http.get(
                f"{self.base_url}/internal/v1/providers",
                params={"probe_ollama": str(probe_ollama).lower()},
                headers=self._headers(scopes=("capabilities:read",)),
                timeout=self.timeout_seconds,
            )
            if response.status_code == 200:
                return response.json()
        except Exception:
            return None
        return None

    async def discover_models(
        self,
        provider: str,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> dict[str, Any]:
        if not self.secret:
            return {"ok": False, "error_code": "INTERNAL_AUTH_UNCONFIGURED", "detail": "INTERNAL_SERVICE_SECRET is not set."}
        try:
            response = await self.http.post(
                f"{self.base_url}/internal/v1/providers/{provider}/models",
                headers=self._headers(scopes=("models:read",)),
                json={"api_key": api_key, "base_url": base_url},
                timeout=self.timeout_seconds,
            )
            if response.status_code == 200:
                return {"ok": True, "data": response.json()}
            return {
                "ok": False,
                "status_code": response.status_code,
                "detail": response.text[:300],
            }
        except Exception as exc:
            return {"ok": False, "error_code": "AI_ENGINE_UNREACHABLE", "detail": type(exc).__name__}

    async def test_provider(
        self,
        provider: str,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> dict[str, Any] | None:
        if not self.secret:
            return None
        try:
            response = await self.http.post(
                f"{self.base_url}/internal/v1/providers/{provider}/test",
                headers=self._headers(scopes=("models:test",)),
                json={"api_key": api_key, "base_url": base_url},
                timeout=self.timeout_seconds,
            )
            if response.status_code == 200:
                return response.json()
        except Exception:
            return None
        return None

    async def start_execution(
        self,
        *,
        workspace_id: str,
        user_id: str,
        run_id: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        if not self.secret:
            return {"ok": False, "error_code": "INTERNAL_AUTH_UNCONFIGURED", "detail": "INTERNAL_SERVICE_SECRET is not set."}
        run_timeout = max(self.timeout_seconds, 120.0)
        try:
            response = await self.http.post(
                f"{self.base_url}/internal/v1/runs",
                headers=self._headers(
                    scopes=("runs:execute",),
                    tenant_id=workspace_id,
                    user_id=user_id,
                    run_id=run_id,
                ),
                json=payload,
                timeout=run_timeout,
            )
            if response.status_code in {200, 202}:
                return {"ok": True, "status_code": response.status_code, "data": response.json()}
            return {
                "ok": False,
                "status_code": response.status_code,
                "error_code": "AI_ENGINE_REJECTED",
                "detail": response.text[:400],
            }
        except Exception as exc:
            return {"ok": False, "error_code": "AI_ENGINE_UNREACHABLE", "detail": type(exc).__name__}

    async def cancel_execution(self, *, workspace_id: str, user_id: str, run_id: str) -> dict[str, Any]:
        if not self.secret:
            return {"ok": False, "error_code": "INTERNAL_AUTH_UNCONFIGURED"}
        try:
            response = await self.http.post(
                f"{self.base_url}/internal/v1/runs/{run_id}/cancel",
                headers=self._headers(
                    scopes=("runs:cancel",),
                    tenant_id=workspace_id,
                    user_id=user_id,
                    run_id=run_id,
                ),
                timeout=self.timeout_seconds,
            )
            return {"ok": response.status_code in {200, 202, 404}, "status_code": response.status_code}
        except Exception as exc:
            return {"ok": False, "error_code": "AI_ENGINE_UNREACHABLE", "detail": type(exc).__name__}

    async def resume_execution(
        self, *, workspace_id: str, user_id: str, run_id: str, decision: dict[str, Any]
    ) -> dict[str, Any]:
        if not self.secret:
            return {"ok": False, "error_code": "INTERNAL_AUTH_UNCONFIGURED"}
        run_timeout = max(self.timeout_seconds, 120.0)
        try:
            response = await self.http.post(
                f"{self.base_url}/internal/v1/runs/{run_id}/resume",
                headers=self._headers(
                    scopes=("runs:resume",),
                    tenant_id=workspace_id,
                    user_id=user_id,
                    run_id=run_id,
                ),
                json=decision,
                timeout=run_timeout,
            )
            if response.status_code in {200, 202}:
                return {"ok": True, "status_code": response.status_code, "data": response.json()}
            return {"ok": False, "status_code": response.status_code, "detail": response.text[:400]}
        except Exception as exc:
            return {"ok": False, "error_code": "AI_ENGINE_UNREACHABLE", "detail": type(exc).__name__}
