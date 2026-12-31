"""Provider capability discovery without ever exposing raw API keys."""

from __future__ import annotations

from typing import Any

from app.config import EngineSettings


def build_provider_summary(settings: EngineSettings) -> dict[str, Any]:
    """Return configured provider availability and default model IDs (no secrets)."""
    providers = {
        "ollama": {
            "label": "Ollama (Local)",
            "configured": bool(settings.ollama_base_url.strip()),
            "default_model": settings.ollama_default_model or None,
            "local": True,
        },
        "groq": {
            "label": "Groq",
            "configured": bool(settings.groq_api_key.strip()),
            "default_model": settings.groq_default_model,
            "guard_model": settings.groq_guard_model,
            "local": False,
        },
        "gemini": {
            "label": "Google Gemini",
            "configured": bool(settings.gemini_api_key.strip()),
            "default_model": settings.gemini_default_model,
            "local": False,
        },
        "deepseek": {
            "label": "DeepSeek",
            "configured": bool(settings.deepseek_api_key.strip()),
            "default_model": settings.deepseek_default_model,
            "local": False,
        },
        "openai": {
            "label": "OpenAI",
            "configured": bool(settings.openai_api_key.strip()),
            "default_model": settings.openai_default_model,
            "local": False,
        },
    }
    default_provider = next(
        (name for name in ("groq", "gemini", "deepseek", "openai") if providers[name]["configured"]),
        "ollama",
    )
    aliases = {
        "fast": providers[default_provider]["default_model"],
        "balanced": providers[default_provider]["default_model"],
        "reasoning": (
            settings.deepseek_default_model
            if providers["deepseek"]["configured"]
            else providers[default_provider]["default_model"]
        ),
        "safety_guard": (
            settings.groq_guard_model
            if providers["groq"]["configured"]
            else settings.openai_default_model
        ),
    }
    return {
        "default_provider": default_provider,
        "providers": providers,
        "aliases": aliases,
        "embedding_backend": settings.rag_embedding_backend,
        "langgraph_runtime": "enabled",
    }
