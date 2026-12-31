"""Provider-specific async HTTP adapters behind a unified BaseLLMAdapter interface."""

from __future__ import annotations

import asyncio
import json
import time
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.llm.types import (
    ChatMessage,
    LLMAuthError,
    LLMProviderError,
    LLMRateLimitError,
    LLMResponse,
    LLMStreamChunk,
    LLMTimeoutError,
    LLMUnavailableError,
    ModelInfo,
    ProviderHealthResult,
    ProviderName,
)


def _parse_retry_after(headers: httpx.Headers) -> float | None:
    raw = headers.get("retry-after")
    if not raw:
        return None
    try:
        return max(0.0, float(raw.strip()))
    except ValueError:
        return None


def _raise_for_provider_status(provider: ProviderName, response: httpx.Response) -> None:
    status = response.status_code
    if 200 <= status < 300:
        return
    # Never echo back secrets; keep only bounded provider error text.
    snippet = (response.text or "")[:300]
    if status in {401, 403}:
        raise LLMAuthError(
            f"{provider} authentication failed (HTTP {status}). Check API key credentials.",
            provider=provider,
            status_code=status,
        )
    if status == 429:
        retry_after = _parse_retry_after(response.headers)
        raise LLMRateLimitError(
            f"{provider} rate limit exceeded (HTTP 429).",
            provider=provider,
            retry_after_seconds=retry_after,
        )
    if status >= 500:
        raise LLMUnavailableError(
            f"{provider} server error (HTTP {status}): {snippet}",
            provider=provider,
            status_code=status,
        )
    raise LLMProviderError(
        f"{provider} request rejected (HTTP {status}): {snippet}",
        provider=provider,
        status_code=status,
    )


class BaseLLMAdapter(ABC):
    provider: ProviderName
    supports_streaming: bool = True

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str = "",
        timeout_seconds: float = 60.0,
        max_retries: int = 2,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key.strip()
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.transport = transport

    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            timeout=timeout if timeout is not None else self.timeout_seconds,
            transport=self.transport,
        )

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    @abstractmethod
    async def list_models(self) -> list[ModelInfo]:
        """Discover available models directly from the provider API."""

    @abstractmethod
    async def generate(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Execute a non-streaming chat completion."""

    @abstractmethod
    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> AsyncIterator[LLMStreamChunk]:
        """Stream completion deltas."""

    async def test_connectivity(self, *, timeout_seconds: float = 4.0) -> ProviderHealthResult:
        if not self.is_configured:
            return ProviderHealthResult(
                provider=self.provider,
                reachable=False,
                authenticated=False,
                error_code="MISSING_CREDENTIALS",
                detail=f"No API key configured for {self.provider}.",
            )
        started = time.perf_counter()
        try:
            old_timeout = self.timeout_seconds
            old_retries = self.max_retries
            self.timeout_seconds = timeout_seconds
            self.max_retries = 0
            try:
                models = await self.list_models()
            finally:
                self.timeout_seconds = old_timeout
                self.max_retries = old_retries
            latency = round((time.perf_counter() - started) * 1000, 2)
            return ProviderHealthResult(
                provider=self.provider,
                reachable=True,
                authenticated=True,
                latency_ms=latency,
                http_status=200,
                model_count=len(models),
            )
        except LLMAuthError as exc:
            return ProviderHealthResult(
                provider=self.provider,
                reachable=True,
                authenticated=False,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                http_status=exc.status_code,
                error_code="AUTH_FAILED",
                detail=str(exc),
            )
        except LLMRateLimitError as exc:
            return ProviderHealthResult(
                provider=self.provider,
                reachable=True,
                authenticated=True,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                http_status=429,
                error_code="RATE_LIMITED",
                detail=str(exc),
            )
        except LLMTimeoutError as exc:
            return ProviderHealthResult(
                provider=self.provider,
                reachable=False,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                error_code="TIMEOUT",
                detail=str(exc),
            )
        except LLMProviderError as exc:
            return ProviderHealthResult(
                provider=self.provider,
                reachable=False,
                latency_ms=round((time.perf_counter() - started) * 1000, 2),
                http_status=exc.status_code,
                error_code="PROVIDER_ERROR",
                detail=str(exc),
            )

    async def _request_with_retries(
        self,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        json_body: dict[str, Any] | None = None,
    ) -> httpx.Response:
        attempts = max(1, self.max_retries + 1)
        last_exc: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                async with self._client() as client:
                    response = await client.request(method, url, headers=headers, json=json_body)
                if response.status_code == 429 and attempt < attempts:
                    delay = _parse_retry_after(response.headers)
                    wait_s = min(delay if delay is not None else 0.05 * (2 ** (attempt - 1)), 2.0)
                    await asyncio.sleep(wait_s)
                    continue
                if response.status_code >= 500 and attempt < attempts:
                    await asyncio.sleep(0.05 * (2 ** (attempt - 1)))
                    continue
                _raise_for_provider_status(self.provider, response)
                return response
            except httpx.TimeoutException as exc:
                last_exc = LLMTimeoutError(f"{self.provider} request timed out.", provider=self.provider)
                _ = exc
                if attempt < attempts:
                    await asyncio.sleep(0.05 * (2 ** (attempt - 1)))
                    continue
            except httpx.RequestError as exc:
                last_exc = LLMUnavailableError(
                    f"{self.provider} unreachable ({type(exc).__name__}).", provider=self.provider
                )
                if attempt < attempts:
                    await asyncio.sleep(0.05 * (2 ** (attempt - 1)))
                    continue
            except LLMProviderError:
                raise
        assert last_exc is not None
        raise last_exc


class OllamaAdapter(BaseLLMAdapter):
    """Local Ollama adapter using `/api/tags` discovery and `/api/chat` (NDJSON streaming)."""

    provider: ProviderName = "ollama"

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:11434",
        **kwargs: Any,
    ) -> None:
        super().__init__(base_url=base_url, api_key="", **kwargs)

    @property
    def is_configured(self) -> bool:
        return bool(self.base_url)

    async def list_models(self) -> list[ModelInfo]:
        response = await self._request_with_retries("GET", f"{self.base_url}/api/tags")
        data = response.json()
        models: list[ModelInfo] = []
        for item in data.get("models") or []:
            name = str(item.get("name") or item.get("model") or "").strip()
            if not name:
                continue
            details = item.get("details") or {}
            models.append(
                ModelInfo(
                    id=name,
                    label=name,
                    provider="ollama",
                    supports_streaming=True,
                    metadata={
                        "parameter_size": details.get("parameter_size"),
                        "family": details.get("family"),
                        "size_bytes": item.get("size"),
                    },
                )
            )
        return sorted(models, key=lambda m: m.id)

    async def generate(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        started = time.perf_counter()
        options: dict[str, Any] = {"temperature": temperature}
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        payload = {
            "model": model,
            "messages": [m.model_dump() for m in messages],
            "stream": False,
            "options": options,
        }
        response = await self._request_with_retries("POST", f"{self.base_url}/api/chat", json_body=payload)
        data = response.json()
        content = str((data.get("message") or {}).get("content") or "")
        prompt_tokens = int(data.get("prompt_eval_count") or 0)
        completion_tokens = int(data.get("eval_count") or 0)
        return LLMResponse(
            provider="ollama",
            model=model,
            content=content,
            finish_reason=data.get("done_reason"),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=prompt_tokens + completion_tokens,
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> AsyncIterator[LLMStreamChunk]:
        options: dict[str, Any] = {"temperature": temperature}
        if max_tokens is not None:
            options["num_predict"] = max_tokens
        payload = {
            "model": model,
            "messages": [m.model_dump() for m in messages],
            "stream": True,
            "options": options,
        }
        try:
            async with self._client() as client:
                async with client.stream("POST", f"{self.base_url}/api/chat", json=payload) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        _raise_for_provider_status("ollama", response)
                    async for line in response.aiter_lines():
                        if not line.strip():
                            continue
                        chunk = json.loads(line)
                        delta = str((chunk.get("message") or {}).get("content") or "")
                        done = bool(chunk.get("done", False))
                        if delta or done:
                            yield LLMStreamChunk(provider="ollama", model=model, delta=delta, done=done)
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError("ollama stream timed out.", provider="ollama") from exc
        except httpx.RequestError as exc:
            raise LLMUnavailableError(f"ollama unreachable ({type(exc).__name__}).", provider="ollama") from exc


class OpenAICompatibleAdapter(BaseLLMAdapter):
    """Unified adapter for OpenAI, Groq, and DeepSeek official REST APIs."""

    def __init__(
        self,
        provider: ProviderName,
        base_url: str,
        api_key: str = "",
        **kwargs: Any,
    ) -> None:
        self.provider = provider
        super().__init__(base_url=base_url, api_key=api_key, **kwargs)

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise LLMAuthError(f"No API key configured for {self.provider}.", provider=self.provider, status_code=401)
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

    async def list_models(self) -> list[ModelInfo]:
        response = await self._request_with_retries("GET", f"{self.base_url}/models", headers=self._headers())
        data = response.json()
        models: list[ModelInfo] = []
        for item in data.get("data") or []:
            model_id = str(item.get("id") or "").strip()
            if not model_id:
                continue
            models.append(
                ModelInfo(
                    id=model_id,
                    label=model_id,
                    provider=self.provider,
                    supports_streaming=True,
                    context_window=item.get("context_window"),
                    metadata={"owned_by": item.get("owned_by")},
                )
            )
        return sorted(models, key=lambda m: m.id)

    async def generate(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        started = time.perf_counter()
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in messages],
            "temperature": temperature,
            "stream": False,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        response = await self._request_with_retries(
            "POST", f"{self.base_url}/chat/completions", headers=self._headers(), json_body=payload
        )
        data = response.json()
        choice = (data.get("choices") or [{}])[0]
        content = str((choice.get("message") or {}).get("content") or "")
        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)
        return LLMResponse(
            provider=self.provider,
            model=str(data.get("model") or model),
            content=content,
            finish_reason=choice.get("finish_reason"),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=int(usage.get("total_tokens") or (prompt_tokens + completion_tokens)),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> AsyncIterator[LLMStreamChunk]:
        payload: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in messages],
            "temperature": temperature,
            "stream": True,
        }
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        try:
            async with self._client() as client:
                async with client.stream(
                    "POST", f"{self.base_url}/chat/completions", headers=self._headers(), json=payload
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        _raise_for_provider_status(self.provider, response)
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if raw == "[DONE]":
                            yield LLMStreamChunk(provider=self.provider, model=model, delta="", done=True)
                            return
                        event = json.loads(raw)
                        choice = (event.get("choices") or [{}])[0]
                        delta = str((choice.get("delta") or {}).get("content") or "")
                        if delta:
                            yield LLMStreamChunk(provider=self.provider, model=model, delta=delta, done=False)
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError(f"{self.provider} stream timed out.", provider=self.provider) from exc
        except httpx.RequestError as exc:
            raise LLMUnavailableError(
                f"{self.provider} unreachable ({type(exc).__name__}).", provider=self.provider
            ) from exc


class GeminiAdapter(BaseLLMAdapter):
    """Google Gemini adapter using `x-goog-api-key` header (never leaked in query strings)."""

    provider: ProviderName = "gemini"

    def __init__(
        self,
        api_key: str = "",
        base_url: str = "https://generativelanguage.googleapis.com/v1beta",
        **kwargs: Any,
    ) -> None:
        super().__init__(base_url=base_url, api_key=api_key, **kwargs)

    def _headers(self) -> dict[str, str]:
        if not self.api_key:
            raise LLMAuthError("No API key configured for gemini.", provider="gemini", status_code=401)
        return {
            "x-goog-api-key": self.api_key,
            "Content-Type": "application/json",
        }

    def _format_contents(self, messages: list[ChatMessage]) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
        system_parts: list[dict[str, str]] = []
        contents: list[dict[str, Any]] = []
        for msg in messages:
            if msg.role == "system":
                system_parts.append({"text": msg.content})
            else:
                role = "model" if msg.role == "assistant" else "user"
                contents.append({"role": role, "parts": [{"text": msg.content}]})
        system_instruction = {"parts": system_parts} if system_parts else None
        return system_instruction, contents

    async def list_models(self) -> list[ModelInfo]:
        response = await self._request_with_retries("GET", f"{self.base_url}/models", headers=self._headers())
        data = response.json()
        models: list[ModelInfo] = []
        for item in data.get("models") or []:
            methods = item.get("supportedGenerationMethods") or []
            if methods and "generateContent" not in methods:
                continue
            raw_name = str(item.get("name") or "")
            model_id = raw_name.removeprefix("models/").strip()
            if not model_id:
                continue
            models.append(
                ModelInfo(
                    id=model_id,
                    label=str(item.get("displayName") or model_id),
                    provider="gemini",
                    supports_streaming=True,
                    context_window=item.get("inputTokenLimit"),
                )
            )
        return sorted(models, key=lambda m: m.id)

    async def generate(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        started = time.perf_counter()
        system_instruction, contents = self._format_contents(messages)
        gen_cfg: dict[str, Any] = {"temperature": temperature}
        if max_tokens is not None:
            gen_cfg["maxOutputTokens"] = max_tokens
        payload: dict[str, Any] = {"contents": contents, "generationConfig": gen_cfg}
        if system_instruction is not None:
            payload["systemInstruction"] = system_instruction

        response = await self._request_with_retries(
            "POST",
            f"{self.base_url}/models/{model}:generateContent",
            headers=self._headers(),
            json_body=payload,
        )
        data = response.json()
        candidate = (data.get("candidates") or [{}])[0]
        parts = ((candidate.get("content") or {}).get("parts")) or []
        content = "".join(str(p.get("text") or "") for p in parts)
        usage = data.get("usageMetadata") or {}
        prompt_tokens = int(usage.get("promptTokenCount") or 0)
        completion_tokens = int(usage.get("candidatesTokenCount") or 0)
        return LLMResponse(
            provider="gemini",
            model=model,
            content=content,
            finish_reason=candidate.get("finishReason"),
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            total_tokens=int(usage.get("totalTokenCount") or (prompt_tokens + completion_tokens)),
            latency_ms=round((time.perf_counter() - started) * 1000, 2),
        )

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> AsyncIterator[LLMStreamChunk]:
        system_instruction, contents = self._format_contents(messages)
        gen_cfg: dict[str, Any] = {"temperature": temperature}
        if max_tokens is not None:
            gen_cfg["maxOutputTokens"] = max_tokens
        payload: dict[str, Any] = {"contents": contents, "generationConfig": gen_cfg}
        if system_instruction is not None:
            payload["systemInstruction"] = system_instruction

        try:
            async with self._client() as client:
                async with client.stream(
                    "POST",
                    f"{self.base_url}/models/{model}:streamGenerateContent?alt=sse",
                    headers=self._headers(),
                    json=payload,
                ) as response:
                    if response.status_code >= 400:
                        await response.aread()
                        _raise_for_provider_status("gemini", response)
                    async for line in response.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        raw = line[5:].strip()
                        if not raw:
                            continue
                        event = json.loads(raw)
                        candidate = (event.get("candidates") or [{}])[0]
                        parts = ((candidate.get("content") or {}).get("parts")) or []
                        delta = "".join(str(p.get("text") or "") for p in parts)
                        if delta:
                            yield LLMStreamChunk(provider="gemini", model=model, delta=delta, done=False)
                    yield LLMStreamChunk(provider="gemini", model=model, delta="", done=True)
        except httpx.TimeoutException as exc:
            raise LLMTimeoutError("gemini stream timed out.", provider="gemini") from exc
        except httpx.RequestError as exc:
            raise LLMUnavailableError(f"gemini unreachable ({type(exc).__name__}).", provider="gemini") from exc
