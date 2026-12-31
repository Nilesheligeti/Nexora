"""Typed environment configuration for the AgentForge Control Plane API."""

from __future__ import annotations

import secrets
from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve repo root `.env` if present without overwriting OS env vars.
_REPO_ROOT = Path(__file__).resolve().parents[3]


class ApiSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=str(_REPO_ROOT / ".env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_env: str = "development"
    log_level: str = "INFO"
    log_json: bool = True
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173,http://localhost:8080"

    api_host: str = "127.0.0.1"
    api_port: int = 8000

    # Security secrets — auto-generated ephemeral dev values if unset; fail-fast in production.
    jwt_secret: str = ""
    internal_service_secret: str = ""
    field_encryption_key: str = ""
    internal_jwt_ttl_seconds: int = Field(default=60, ge=10, le=300)

    # AI Engine boundary
    ai_engine_url: str = "http://127.0.0.1:8001"
    service_request_timeout_seconds: float = Field(default=10.0, ge=1.0, le=120.0)

    # PostgreSQL 16 + pgvector
    database_url: str = ""
    postgres_app_schema: str = "app"
    db_pool_size: int = Field(default=5, ge=1, le=50)
    db_max_overflow: int = Field(default=10, ge=0, le=100)
    db_connect_timeout_seconds: int = Field(default=3, ge=1, le=30)

    # Redis 7
    cache_use_redis: bool = True
    redis_url: str = "redis://127.0.0.1:6379/0"
    redis_connect_timeout_seconds: float = 1.5
    redis_socket_timeout_seconds: float = 1.0
    redis_circuit_reset_seconds: float = 30.0

    # Feature flags surfaced cleanly via /v1/capabilities (no secrets!)
    safety_fail_closed: bool = True
    grounding_verification_enabled: bool = True
    evidence_quality_enabled: bool = False
    web_hitl_enabled: bool = True
    agent_memory_enabled: bool = False
    rag_embedding_backend: str = "local"
    max_upload_bytes: int = 10_485_760

    @property
    def cors_origin_list(self) -> list[str]:
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def is_production(self) -> bool:
        return self.app_env.strip().lower() == "production"

    @model_validator(mode="after")
    def _validate_secrets(self) -> "ApiSettings":
        if self.is_production:
            for field_name in ("jwt_secret", "internal_service_secret", "field_encryption_key"):
                value = getattr(self, field_name)
                if not value or len(value) < 32:
                    raise ValueError(
                        f"{field_name.upper()} must be at least 32 characters when APP_ENV=production."
                    )
        else:
            if not self.jwt_secret:
                self.jwt_secret = secrets.token_urlsafe(32)
            if not self.internal_service_secret:
                # Dev fallback stays blank unless explicitly set so cross-process
                # mismatches are surfaced rather than silently using different random keys.
                self.internal_service_secret = ""
        return self


@lru_cache(maxsize=1)
def get_settings() -> ApiSettings:
    return ApiSettings()
