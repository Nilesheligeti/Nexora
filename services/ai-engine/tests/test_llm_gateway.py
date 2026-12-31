"""Tests for the unified 5-provider LLM gateway (Ollama, Groq, Gemini, DeepSeek, OpenAI)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from agentforge_common.internal_auth import mint_internal_token
from fastapi.testclient import TestClient

from app.config import EngineSettings
from app.llm import (
    ChatMessage,
    LLMAuthError,
    LLMRateLimitError,
    UnifiedLLMGateway,
)
from app.main import create_app

_SECRET = "test-internal-secret-value-at-least-32-chars"


def _mock_ollama_handler(request: httpx.Request) -> httpx.Response:
    if request.url.path == "/api/tags":
        return httpx.Response(
            200,
            json={
                "models": [
                    {"name": "llama3.2:latest", "size": 2000000000, "details": {"parameter_size": "3B"}},
                    {"name": "qwen2.5-coder:7b", "size": 4500000000, "details": {"parameter_size": "7B"}},
                ]
            },
        )
    if request.url.path == "/api/chat":
        body = json.loads(request.content.decode())
        if body.get("stream"):
            ndjson = (
                json.dumps({"message": {"content": "Hello "}, "done": False})
                + "\n"
                + json.dumps({"message": {"content": "world"}, "done": True})
                + "\n"
            )
            return httpx.Response(200, text=ndjson, headers={"content-type": "application/x-ndjson"})
        return httpx.Response(
            200,
            json={
                "message": {"content": "Ollama response"},
                "done_reason": "stop",
                "prompt_eval_count": 10,
                "eval_count": 5,
            },
        )
    return httpx.Response(404)


def _mock_openai_compat_handler(provider_label: str, expected_key: str):
    def _handler(request: httpx.Request) -> httpx.Response:
        if request.headers.get("Authorization") != f"Bearer {expected_key}":
            return httpx.Response(401, json={"error": {"message": "Invalid API key"}})
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={"data": [{"id": f"{provider_label}-fast"}, {"id": f"{provider_label}-pro"}]},
            )
        if request.url.path.endswith("/chat/completions"):
            body = json.loads(request.content.decode())
            if body.get("stream"):
                sse = (
                    f'data: {json.dumps({"choices": [{"delta": {"content": "Hi "}}]})}\n\n'
                    f'data: {json.dumps({"choices": [{"delta": {"content": provider_label}}]})}\n\n'
                    "data: [DONE]\n\n"
                )
                return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
            return httpx.Response(
                200,
                json={
                    "model": body["model"],
                    "choices": [{"message": {"content": f"{provider_label} ok"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16},
                },
            )
        return httpx.Response(404)

    return _handler


def _mock_gemini_handler(expected_key: str):
    def _handler(request: httpx.Request) -> httpx.Response:
        # API key MUST be in header, never leaked in query string!
        assert "key=" not in str(request.url)
        if request.headers.get("x-goog-api-key") != expected_key:
            return httpx.Response(403, json={"error": {"message": "Forbidden"}})
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "models": [
                        {
                            "name": "models/gemini-2.5-flash",
                            "displayName": "Gemini 2.5 Flash",
                            "supportedGenerationMethods": ["generateContent"],
                            "inputTokenLimit": 1000000,
                        },
                        {
                            "name": "models/text-embedding-004",
                            "displayName": "Embedding Only",
                            "supportedGenerationMethods": ["embedContent"],
                        },
                    ]
                },
            )
        if ":streamGenerateContent" in request.url.path:
            sse = (
                f'data: {json.dumps({"candidates": [{"content": {"parts": [{"text": "Gem "}]}}]})}\n\n'
                f'data: {json.dumps({"candidates": [{"content": {"parts": [{"text": "stream"}]}}]})}\n\n'
            )
            return httpx.Response(200, text=sse, headers={"content-type": "text/event-stream"})
        if ":generateContent" in request.url.path:
            return httpx.Response(
                200,
                json={
                    "candidates": [
                        {"content": {"parts": [{"text": "gemini ok"}]}, "finishReason": "STOP"}
                    ],
                    "usageMetadata": {
                        "promptTokenCount": 8,
                        "candidatesTokenCount": 3,
                        "totalTokenCount": 11,
                    },
                },
            )
        return httpx.Response(404)

    return _handler


def _build_gateway(settings: EngineSettings) -> UnifiedLLMGateway:
    return UnifiedLLMGateway(
        settings,
        transports={
            "ollama": httpx.MockTransport(_mock_ollama_handler),
            "groq": httpx.MockTransport(_mock_openai_compat_handler("groq", "gk-test")),
            "gemini": httpx.MockTransport(_mock_gemini_handler("gem-test")),
            "deepseek": httpx.MockTransport(_mock_openai_compat_handler("deepseek", "dk-test")),
            "openai": httpx.MockTransport(_mock_openai_compat_handler("openai", "ok-test")),
        },
    )


@pytest.mark.asyncio
async def test_all_five_providers_discover_generate_and_stream() -> None:
    settings = EngineSettings(
        app_env="test",
        ollama_base_url="http://127.0.0.1:11434",
        groq_api_key="gk-test",
        gemini_api_key="gem-test",
        deepseek_api_key="dk-test",
        openai_api_key="ok-test",
        llm_max_retries=0,
    )
    gw = _build_gateway(settings)
    msgs = [ChatMessage(role="user", content="ping")]

    # Defaults to Ollama when available with installed models
    assert await gw.resolve_default_provider() == "ollama"

    # 1. Ollama
    ollama_models = await gw.discover_models("ollama")
    assert [m.id for m in ollama_models] == ["llama3.2:latest", "qwen2.5-coder:7b"]
    ollama_resp = await gw.generate(msgs, provider="ollama")
    assert ollama_resp.content == "Ollama response"
    ollama_stream = "".join([c.delta async for c in gw.stream(msgs, provider="ollama")])
    assert ollama_stream == "Hello world"

    # 2, 4, 5. Groq, DeepSeek, OpenAI
    for name in ("groq", "deepseek", "openai"):
        models = await gw.discover_models(name)  # type: ignore[arg-type]
        assert len(models) == 2
        resp = await gw.generate(msgs, provider=name)  # type: ignore[arg-type]
        assert resp.content == f"{name} ok"
        streamed = "".join([c.delta async for c in gw.stream(msgs, provider=name)])  # type: ignore[arg-type]
        assert streamed == f"Hi {name}"

    # 3. Google Gemini (embed-only model filtered out, header auth enforced)
    gem_models = await gw.discover_models("gemini")
    assert [m.id for m in gem_models] == ["gemini-2.5-flash"]
    gem_resp = await gw.generate(msgs, provider="gemini")
    assert gem_resp.content == "gemini ok"
    gem_stream = "".join([c.delta async for c in gw.stream(msgs, provider="gemini")])
    assert gem_stream == "Gem stream"


@pytest.mark.asyncio
async def test_rate_limit_retry_auth_error_and_ollama_fallback() -> None:
    calls = {"count": 0}

    def _flaky_429(request: httpx.Request) -> httpx.Response:
        calls["count"] += 1
        if calls["count"] == 1:
            return httpx.Response(429, headers={"retry-after": "0"})
        return httpx.Response(
            200,
            json={
                "model": "gpt-4o-mini",
                "choices": [{"message": {"content": "recovered"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
            },
        )

    def _offline_ollama(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    def _always_429(request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, headers={"retry-after": "0"})

    settings = EngineSettings(
        app_env="test",
        ollama_base_url="http://127.0.0.1:11434",
        openai_api_key="ok-test",
        groq_api_key="wrong-key",
        deepseek_api_key="dk-test",
        llm_max_retries=1,
    )
    gw = UnifiedLLMGateway(
        settings,
        transports={
            "ollama": httpx.MockTransport(_offline_ollama),
            "openai": httpx.MockTransport(_flaky_429),
            "groq": httpx.MockTransport(_mock_openai_compat_handler("groq", "real-key")),
            "deepseek": httpx.MockTransport(_always_429),
        },
    )

    # When Ollama is unreachable, defaults cleanly to configured cloud provider
    assert await gw.resolve_default_provider() == "groq"

    # OpenAI retries once after 429 and succeeds
    resp = await gw.generate([ChatMessage(role="user", content="hi")], provider="openai")
    assert resp.content == "recovered"
    assert calls["count"] == 2

    # Invalid Groq key yields LLMAuthError
    with pytest.raises(LLMAuthError):
        await gw.discover_models("groq")

    # Exhausted DeepSeek 429 yields LLMRateLimitError
    with pytest.raises(LLMRateLimitError):
        await gw.discover_models("deepseek")


def test_internal_provider_endpoints_hide_secrets(tmp_path: Path) -> None:
    secret_key = "sk-never-leak-this-secret-value-xyz"
    settings = EngineSettings(
        app_env="test",
        log_json=False,
        internal_service_secret=_SECRET,
        database_url="",
        ollama_base_url="http://127.0.0.1:11434",
        openai_api_key=secret_key,
        checkpoint_sqlite_path=str(tmp_path / "llm_api_ckpt.db"),
        cache_use_redis=False,
    )
    gw = _build_gateway(settings)
    app = create_app(settings, llm_gateway=gw)
    token = mint_internal_token(_SECRET, scopes=("capabilities:read", "models:read", "models:test"))
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        catalog = client.get("/internal/v1/providers?probe_ollama=true", headers=headers)
        assert catalog.status_code == 200
        assert secret_key not in catalog.text
        assert catalog.json()["default_provider"] == "ollama"

        models = client.post("/internal/v1/providers/ollama/models", headers=headers, json={})
        assert models.status_code == 200
        assert len(models.json()["models"]) == 2

        tested = client.post("/internal/v1/providers/ollama/test", headers=headers, json={})
        assert tested.status_code == 200
        assert tested.json()["reachable"] is True
        assert tested.json()["model_count"] == 2
