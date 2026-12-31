"""Shared types and error hierarchy for unified LLM provider adapters."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

ProviderName = Literal["ollama", "groq", "gemini", "deepseek", "openai"]

SUPPORTED_PROVIDERS: tuple[ProviderName, ...] = (
    "ollama",
    "groq",
    "gemini",
    "deepseek",
    "openai",
)

PROVIDER_LABELS: dict[ProviderName, str] = {
    "ollama": "Ollama (Local)",
    "groq": "Groq",
    "gemini": "Google Gemini",
    "deepseek": "DeepSeek",
    "openai": "OpenAI",
}


class LLMProviderError(RuntimeError):
    """Base error raised by any LLM provider adapter."""

    def __init__(self, message: str, *, provider: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code


class LLMAuthError(LLMProviderError):
    """Invalid, expired, or missing provider credentials (HTTP 401/403)."""


class LLMRateLimitError(LLMProviderError):
    """Provider quota or rate limit exceeded (HTTP 429)."""

    def __init__(
        self,
        message: str,
        *,
        provider: str,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message, provider=provider, status_code=429)
        self.retry_after_seconds = retry_after_seconds


class LLMTimeoutError(LLMProviderError):
    """Request timed out waiting for the provider."""


class LLMUnavailableError(LLMProviderError):
    """Provider endpoint unreachable or returned 5xx."""


class ChatMessage(BaseModel):
    role: Literal["system", "user", "assistant"]
    content: str


class ModelInfo(BaseModel):
    id: str
    label: str
    provider: ProviderName
    supports_streaming: bool = True
    context_window: int | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class LLMResponse(BaseModel):
    provider: ProviderName
    model: str
    content: str
    finish_reason: str | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    latency_ms: float = 0.0


class LLMStreamChunk(BaseModel):
    provider: ProviderName
    model: str
    delta: str
    done: bool = False


class ProviderHealthResult(BaseModel):
    provider: ProviderName
    reachable: bool
    authenticated: bool | None = None
    latency_ms: float | None = None
    http_status: int | None = None
    model_count: int = 0
    error_code: str | None = None
    detail: str | None = None
