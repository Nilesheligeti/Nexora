"""Foundation tests for the AgentForge Control Plane API."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.config import ApiSettings
from app.main import create_app


def _make_settings(**overrides) -> ApiSettings:
    defaults = {
        "app_env": "test",
        "log_json": False,
        "internal_service_secret": "test-internal-secret-value-at-least-32-chars",
        "database_url": "",
        "cache_use_redis": False,
    }
    defaults.update(overrides)
    return ApiSettings(**defaults)


def test_healthz_returns_ok_and_correlation_id() -> None:
    app = create_app(_make_settings())
    with TestClient(app) as client:
        response = client.get("/healthz", headers={"X-Correlation-ID": "cid-test-123"})
    assert response.status_code == 200
    assert response.json()["status"] == "ok"
    assert response.headers["X-Correlation-ID"] == "cid-test-123"


def test_capabilities_never_exposes_secrets() -> None:
    secret = "super-secret-value-that-must-not-leak-123456"
    app = create_app(_make_settings(internal_service_secret=secret, jwt_secret=secret))
    with TestClient(app) as client:
        response = client.get("/v1/capabilities")
    assert response.status_code == 200
    text = response.text
    assert secret not in text
    body = response.json()
    assert body["service"] == "agentforge-api"
    assert "features" in body
    assert "uploads" in body


def test_readyz_reports_degraded_when_ai_engine_unreachable() -> None:
    app = create_app(_make_settings(ai_engine_url="http://127.0.0.1:59999"))
    with TestClient(app) as client:
        response = client.get("/readyz")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "degraded"
    assert body["checks"]["postgres"]["status"] == "unconfigured"
    assert body["checks"]["redis"]["status"] == "disabled"
    assert body["checks"]["ai_engine"]["status"] == "unreachable"
