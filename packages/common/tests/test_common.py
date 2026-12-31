"""Unit tests for shared AgentForge foundation utilities."""

from __future__ import annotations

import pytest

from agentforge_common.errors import problem_response
from agentforge_common.internal_auth import (
    InternalTokenError,
    mint_internal_token,
    verify_internal_token,
)
from agentforge_common.logging import redact_secrets, set_correlation_id
from agentforge_common.redis_client import ResilientRedisClient

_SECRET = "unit-test-internal-service-secret-32-chars"


def test_internal_token_roundtrip_and_wrong_secret() -> None:
    token = mint_internal_token(
        _SECRET,
        tenant_id="ws-1",
        user_id="u-1",
        run_id="r-1",
        scopes=("health:read", "runs:execute"),
    )
    claims = verify_internal_token(token, _SECRET)
    assert claims.tenant_id == "ws-1"
    assert claims.user_id == "u-1"
    assert claims.run_id == "r-1"
    assert claims.scopes == ("health:read", "runs:execute")

    with pytest.raises(InternalTokenError):
        verify_internal_token(token, "different-secret-value-at-least-32-chars")


def test_secret_redaction_masks_tokens_and_keys() -> None:
    raw = "Authorization: Bearer abc.def.ghi api_key=sk-1234567890abcdef"
    masked = redact_secrets(raw)
    assert "abc.def.ghi" not in masked
    assert "sk-1234567890abcdef" not in masked
    assert "[REDACTED]" in masked


def test_problem_response_includes_correlation_id() -> None:
    set_correlation_id("cid-xyz")
    body = problem_response(
        status=401,
        title="Unauthorized",
        detail="Missing token",
        error_code="AUTH_REQUIRED",
    )
    assert body["status"] == 401
    assert body["error_code"] == "AUTH_REQUIRED"
    assert body["correlation_id"] == "cid-xyz"


def test_redis_circuit_breaker_opens_on_unreachable_host() -> None:
    client = ResilientRedisClient(
        "redis://127.0.0.1:59998/0",
        enabled=True,
        connect_timeout_seconds=0.2,
        socket_timeout_seconds=0.2,
        circuit_reset_seconds=30.0,
    )
    first = client.ping_status()
    assert first["status"] == "unreachable"
    second = client.ping_status()
    assert second["status"] == "circuit_open"
