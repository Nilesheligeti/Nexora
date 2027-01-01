"""UnifiedLLMGateway: switches across Ollama, Groq, Gemini, DeepSeek, and OpenAI seamlessly."""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.config import EngineSettings
from app.llm.adapters import (
    BaseLLMAdapter,
    GeminiAdapter,
    OllamaAdapter,
    OpenAICompatibleAdapter,
)
from app.llm.types import (
    PROVIDER_LABELS,
    SUPPORTED_PROVIDERS,
    ChatMessage,
    LLMProviderError,
    LLMResponse,
    LLMStreamChunk,
    ModelInfo,
    ProviderHealthResult,
    ProviderName,
)


class UnifiedLLMGateway:
    """Single interface so agents switch providers without changing agent code.

    Defaults to local Ollama automatically when reachable; otherwise selects the first
    configured cloud provider in order: groq -> gemini -> deepseek -> openai.
    """

    def __init__(
        self,
        settings: EngineSettings,
        *,
        transports: dict[str, httpx.AsyncBaseTransport] | None = None,
    ) -> None:
        self.settings = settings
        t_map = transports or {}
        self.adapters: dict[ProviderName, BaseLLMAdapter] = {
            "ollama": OllamaAdapter(
                base_url=settings.ollama_base_url,
                timeout_seconds=settings.llm_request_timeout_seconds,
                max_retries=settings.llm_max_retries,
                transport=t_map.get("ollama"),
            ),
            "groq": OpenAICompatibleAdapter(
                provider="groq",
                base_url="https://api.groq.com/openai/v1",
                api_key=settings.groq_api_key,
                timeout_seconds=settings.llm_request_timeout_seconds,
                max_retries=settings.llm_max_retries,
                transport=t_map.get("groq"),
            ),
            "gemini": GeminiAdapter(
                api_key=settings.gemini_api_key,
                timeout_seconds=settings.llm_request_timeout_seconds,
                max_retries=settings.llm_max_retries,
                transport=t_map.get("gemini"),
            ),
            "deepseek": OpenAICompatibleAdapter(
                provider="deepseek",
                base_url="https://api.deepseek.com/v1",
                api_key=settings.deepseek_api_key,
                timeout_seconds=settings.llm_request_timeout_seconds,
                max_retries=settings.llm_max_retries,
                transport=t_map.get("deepseek"),
            ),
            "openai": OpenAICompatibleAdapter(
                provider="openai",
                base_url="https://api.openai.com/v1",
                api_key=settings.openai_api_key,
                timeout_seconds=settings.llm_request_timeout_seconds,
                max_retries=settings.llm_max_retries,
                transport=t_map.get("openai"),
            ),
        }
        self.default_models: dict[ProviderName, str] = {
            "ollama": settings.ollama_default_model,
            "groq": settings.groq_default_model,
            "gemini": settings.gemini_default_model,
            "deepseek": settings.deepseek_default_model,
            "openai": settings.openai_default_model,
        }

    def get_adapter(self, provider: ProviderName) -> BaseLLMAdapter:
        if provider not in self.adapters:
            raise LLMProviderError(f"Unsupported provider '{provider}'.", provider=str(provider))
        return self.adapters[provider]

    def build_override_adapter(
        self,
        provider: ProviderName,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> BaseLLMAdapter:
        """Create a transient adapter with caller-supplied decrypted credentials (never stored)."""
        base = self.get_adapter(provider)
        if provider == "ollama":
            return OllamaAdapter(
                base_url=base_url or base.base_url,
                timeout_seconds=base.timeout_seconds,
                max_retries=base.max_retries,
                transport=base.transport,
            )
        if provider == "gemini":
            return GeminiAdapter(
                api_key=api_key if api_key is not None else base.api_key,
                base_url=base_url or base.base_url,
                timeout_seconds=base.timeout_seconds,
                max_retries=base.max_retries,
                transport=base.transport,
            )
        return OpenAICompatibleAdapter(
            provider=provider,
            base_url=base_url or base.base_url,
            api_key=api_key if api_key is not None else base.api_key,
            timeout_seconds=base.timeout_seconds,
            max_retries=base.max_retries,
            transport=base.transport,
        )

    async def resolve_default_provider(self, *, probe_timeout: float = 1.5) -> ProviderName | None:
        """Prefer local Ollama whenever reachable; otherwise pick first configured cloud provider."""
        ollama_health = await self.adapters["ollama"].test_connectivity(timeout_seconds=probe_timeout)
        if ollama_health.reachable and ollama_health.model_count > 0:
            return "ollama"
        for candidate in ("groq", "gemini", "deepseek", "openai"):
            if self.adapters[candidate].is_configured:
                return candidate
        if ollama_health.reachable:
            return "ollama"
        return None

    async def list_providers(self, *, probe_ollama: bool = False) -> dict[str, Any]:
        default_provider: ProviderName | None = None
        ollama_status: dict[str, Any] | None = None
        if probe_ollama:
            health = await self.adapters["ollama"].test_connectivity(timeout_seconds=1.5)
            ollama_status = health.model_dump()
            if health.reachable and health.model_count > 0:
                default_provider = "ollama"

        if default_provider is None:
            for candidate in ("groq", "gemini", "deepseek", "openai"):
                if self.adapters[candidate].is_configured:
                    default_provider = candidate
                    break

        items: list[dict[str, Any]] = []
        for name in SUPPORTED_PROVIDERS:
            adapter = self.adapters[name]
            item: dict[str, Any] = {
                "id": name,
                "label": PROVIDER_LABELS[name],
                "local": name == "ollama",
                "configured": adapter.is_configured,
                "default_model": self.default_models[name] or None,
                "supports_streaming": adapter.supports_streaming,
                "is_default": name == default_provider,
            }
            if name == "ollama" and ollama_status is not None:
                item["reachable"] = ollama_status["reachable"]
                item["model_count"] = ollama_status["model_count"]
            items.append(item)

        return {"default_provider": default_provider, "providers": items}

    async def discover_models(
        self,
        provider: ProviderName,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
    ) -> list[ModelInfo]:
        adapter = (
            self.build_override_adapter(provider, api_key=api_key, base_url=base_url)
            if (api_key is not None or base_url is not None)
            else self.get_adapter(provider)
        )
        return await adapter.list_models()

    async def test_provider(
        self,
        provider: ProviderName,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        timeout_seconds: float = 4.0,
    ) -> ProviderHealthResult:
        adapter = (
            self.build_override_adapter(provider, api_key=api_key, base_url=base_url)
            if (api_key is not None or base_url is not None)
            else self.get_adapter(provider)
        )
        return await adapter.test_connectivity(timeout_seconds=timeout_seconds)

    @staticmethod
    def _select_ollama_chat_model(discovered: list[ModelInfo]) -> str:
        """Pick the fastest suitable chat model (skip embeddings and slow thinking models when possible)."""
        chat_models = [m for m in discovered if "embed" not in m.id.lower()]
        if not chat_models:
            return discovered[0].id
        fast_chat = [
            m for m in chat_models if "r1" not in m.id.lower() and "think" not in m.id.lower()
        ]
        candidates = fast_chat or chat_models
        candidates.sort(key=lambda m: int(m.metadata.get("size_bytes") or 10**12))
        return candidates[0].id

    async def generate(
        self,
        messages: list[ChatMessage],
        *,
        provider: ProviderName | None = None,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        chosen_provider = provider or await self.resolve_default_provider()
        if chosen_provider is None:
            raise LLMProviderError(
                "No LLM provider is available. Start local Ollama or configure a cloud API key.",
                provider="none",
            )
        adapter = self.get_adapter(chosen_provider)
        chosen_model = model or self.default_models[chosen_provider]
        if not chosen_model and chosen_provider == "ollama":
            discovered = await adapter.list_models()
            if not discovered:
                raise LLMProviderError("Ollama is running but has no installed models.", provider="ollama")
            chosen_model = self._select_ollama_chat_model(discovered)
        return await adapter.generate(
            messages, model=chosen_model, temperature=temperature, max_tokens=max_tokens
        )

    async def stream(
        self,
        messages: list[ChatMessage],
        *,
        provider: ProviderName | None = None,
        model: str | None = None,
        temperature: float = 0.2,
        max_tokens: int | None = None,
    ) -> AsyncIterator[LLMStreamChunk]:
        chosen_provider = provider or await self.resolve_default_provider()
        if chosen_provider is None:
            raise LLMProviderError(
                "No LLM provider is available. Start local Ollama or configure a cloud API key.",
                provider="none",
            )
        adapter = self.get_adapter(chosen_provider)
        chosen_model = model or self.default_models[chosen_provider]
        if not chosen_model and chosen_provider == "ollama":
            discovered = await adapter.list_models()
            if not discovered:
                raise LLMProviderError("Ollama is running but has no installed models.", provider="ollama")
            chosen_model = self._select_ollama_chat_model(discovered)
        async for chunk in adapter.stream(
            messages, model=chosen_model, temperature=temperature, max_tokens=max_tokens
        ):
            yield chunk
