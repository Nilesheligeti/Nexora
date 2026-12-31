"""Typed environment configuration for the internal AI Execution Engine."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_REPO_ROOT = Path(__file__).resolve().parents[3]


class EngineSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    log_level: str = "INFO"
    log_json: bool = True

    ai_engine_host: str = "127.0.0.1"
    ai_engine_port: int = 8001

    internal_service_secret: str = ""

    # PostgreSQL checkpointer connection (`langgraph` schema)
    database_url: str = ""
    postgres_langgraph_schema: str = "langgraph"
    checkpoint_sqlite_path: str = "data/checkpoints/engine_checkpoints.db"
    db_connect_timeout_seconds: int = Field(default=3, ge=1, le=30)

    # Redis cache / pubsub
    cache_use_redis: bool = True
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_connect_timeout_seconds: float = 1.5
    redis_socket_timeout_seconds: float = 1.0
    redis_circuit_reset_seconds: float = 30.0

    # Provider credentials (used internally only; never serialized in responses!)
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_default_model: str = ""
    groq_api_key: str = ""
    groq_default_model: str = "openai/gpt-oss-120b"
    groq_guard_model: str = "openai/gpt-oss-safeguard-20b"
    gemini_api_key: str = ""
    gemini_default_model: str = "gemini-2.5-flash"
    deepseek_api_key: str = ""
    deepseek_default_model: str = "deepseek-chat"
    openai_api_key: str = ""
    openai_default_model: str = "gpt-4o-mini"
    anthropic_api_key: str = ""
    anthropic_default_model: str = "claude-3-7-sonnet-latest"
    llm_request_timeout_seconds: float = Field(default=60.0, ge=1.0, le=300.0)
    llm_max_retries: int = Field(default=2, ge=0, le=5)

    # Runtime flags
    rag_embedding_backend: str = "local_hash"
    rag_persist_dir: str = "data/rag"
    safety_fail_closed: bool = True
    grounding_verification_enabled: bool = True
    langsmith_tracing: bool = False

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() == "production"

    @model_validator(mode="after")
    def _validate_secrets(self) -> "EngineSettings":
        if self.is_production and (
            not self.internal_service_secret or len(self.internal_service_secret) < 32
        ):
            raise ValueError(
                "INTERNAL_SERVICE_SECRET must be at least 32 characters when APP_ENV=production."
            )
        return self


@lru_cache(maxsize=1)
def get_settings() -> EngineSettings:
    return EngineSettings()
