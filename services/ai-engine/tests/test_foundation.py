"""Foundation tests for the AgentForge AI Execution Engine."""

from __future__ import annotations

from agentforge_common.internal_auth import mint_internal_token
from fastapi.testclient import TestClient

from app.config import EngineSettings
from app.main import create_app

_SECRET = "test-internal-secret-value-at-least-32-chars"


def _make_settings(**overrides) -> EngineSettings:
    defaults = {
        "app_env": "test",
        "log_json": False,
        "internal_service_secret": _SECRET,
        "database_url": "",
        "cache_use_redis": False,
    }
    defaults.update(overrides)
    return EngineSettings(**defaults)


def test_public_liveness_probe() -> None:
    app = create_app(_make_settings())
    with TestClient(app) as client:
        response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["service"] == "agentforge-ai-engine"


def test_internal_endpoints_reject_missing_token() -> None:
    app = create_app(_make_settings())
    with TestClient(app) as client:
        response = client.get("/internal/v1/healthz")
    assert response.status_code == 401
    assert response.json()["error_code"] == "INTERNAL_AUTH_REQUIRED"


def test_internal_endpoints_accept_valid_service_token_and_hide_keys() -> None:
    fake_openai_key = "sk-test-never-expose-this-key-123456"
    app = create_app(_make_settings(openai_api_key=fake_openai_key))
    token = mint_internal_token(_SECRET, scopes=("health:read", "capabilities:read"))
    with TestClient(app) as client:
        health = client.get(
            "/internal/v1/healthz",
            headers={"Authorization": f"Bearer {token}"},
        )
        caps = client.get(
            "/internal/v1/capabilities",
            headers={"Authorization": f"Bearer {token}"},
        )
    assert health.status_code == 200
    assert health.json()["checks"]["postgres"]["status"] == "unconfigured"
    assert caps.status_code == 200
    assert fake_openai_key not in caps.text
    assert caps.json()["providers"]["openai"]["configured"] is True
