"""LLM provider & model configuration management routes (encrypted BYOK, live discovery & tests)."""

from __future__ import annotations

import time
import uuid
from typing import Any, Literal

import httpx
from agentforge_common.url_safety import validate_outbound_url
from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api_responses import ok_response
from app.models import LLMConfiguration, LLMProvider
from app.security import WorkspaceContext, decrypt_secret, encrypt_secret, get_db, require_workspace_role

router = APIRouter(prefix="/v1/workspaces/{workspace_id}/models", tags=["models"])

ProviderType = Literal["ollama", "groq", "gemini", "deepseek", "openai", "anthropic", "openai_compatible"]

_DEFAULT_MODELS_URLS: dict[str, str] = {
    "ollama": "http://127.0.0.1:11434/api/tags",
    "groq": "https://api.groq.com/openai/v1/models",
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models",
    "deepseek": "https://api.deepseek.com/v1/models",
    "openai": "https://api.openai.com/v1/models",
    "anthropic": "https://api.anthropic.com/v1/models",
}

_PROVIDER_CATALOG: list[dict[str, Any]] = [
    {"id": "ollama", "label": "Ollama (Local)", "local": True, "requires_key": False},
    {"id": "groq", "label": "Groq", "local": False, "requires_key": True},
    {"id": "gemini", "label": "Google Gemini", "local": False, "requires_key": True},
    {"id": "deepseek", "label": "DeepSeek", "local": False, "requires_key": True},
    {"id": "openai", "label": "OpenAI", "local": False, "requires_key": True},
]


class SaveProviderRequest(BaseModel):
    provider_type: ProviderType
    display_name: str = Field(min_length=2, max_length=120)
    base_url: str | None = None
    is_enabled: bool = True
    metadata_json: dict[str, Any] = Field(default_factory=dict)
    alias: str | None = Field(default=None, min_length=2, max_length=80)
    model_name: str | None = Field(default=None, min_length=2, max_length=160)
    api_key: str | None = Field(default=None, min_length=1)
    temperature_default: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens_default: int = Field(default=2048, ge=1, le=200_000)
    is_default: bool = False


class DiscoverModelsRequest(BaseModel):
    provider: Literal["ollama", "groq", "gemini", "deepseek", "openai"]
    provider_id: uuid.UUID | None = None
    base_url: str | None = None
    api_key: str | None = None  # Transient only — never persisted or returned!


def _serialize_provider(p: LLMProvider) -> dict[str, Any]:
    return {
        "id": str(p.id),
        "workspace_id": str(p.workspace_id),
        "provider_type": p.provider_type,
        "display_name": p.display_name,
        "base_url": p.base_url,
        "is_enabled": p.is_enabled,
        "metadata_json": p.metadata_json,
        "created_at": p.created_at.isoformat(),
        "updated_at": p.updated_at.isoformat(),
    }


def _serialize_config(c: LLMConfiguration) -> dict[str, Any]:
    return {
        "id": str(c.id),
        "provider_id": str(c.provider_id),
        "alias": c.alias,
        "model_name": c.model_name,
        "has_api_key": c.encrypted_api_key is not None,
        "key_version": c.key_version,
        "temperature_default": c.temperature_default,
        "max_tokens_default": c.max_tokens_default,
        "timeout_seconds": c.timeout_seconds,
        "is_default": c.is_default,
        "is_enabled": c.is_enabled,
        "created_at": c.created_at.isoformat(),
        "updated_at": c.updated_at.isoformat(),
    }


def _models_url_for(provider_type: str, base_url: str | None) -> str:
    if base_url and base_url.strip():
        clean = validate_outbound_url(
            base_url,
            allow_loopback=provider_type in {"ollama", "openai_compatible"},
        ).rstrip("/")
        if provider_type == "ollama" and not clean.endswith("/api/tags"):
            return f"{clean}/api/tags"
        if provider_type in {"openai", "groq", "deepseek", "openai_compatible"} and not clean.endswith("/models"):
            return f"{clean}/models" if clean.endswith("/v1") else f"{clean}/v1/models"
        if provider_type == "gemini" and not clean.endswith("/models"):
            return f"{clean}/models"
        return clean
    return _DEFAULT_MODELS_URLS.get(provider_type, "")


def _auth_headers(provider_type: str, api_key: str) -> dict[str, str]:
    if provider_type == "ollama" or not api_key:
        return {}
    if provider_type == "gemini":
        return {"x-goog-api-key": api_key}
    if provider_type == "anthropic":
        return {"x-api-key": api_key, "anthropic-version": "2023-06-01"}
    return {"Authorization": f"Bearer {api_key}"}


def _parse_models_payload(provider_type: str, payload: dict[str, Any]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    if provider_type == "ollama":
        for m in payload.get("models") or []:
            name = str(m.get("name") or m.get("model") or "").strip()
            if name:
                items.append(
                    {
                        "id": name,
                        "label": name,
                        "provider": "ollama",
                        "supports_streaming": True,
                    }
                )
    elif provider_type == "gemini":
        for m in payload.get("models") or []:
            methods = m.get("supportedGenerationMethods") or []
            if methods and "generateContent" not in methods:
                continue
            model_id = str(m.get("name") or "").removeprefix("models/").strip()
            if model_id:
                items.append(
                    {
                        "id": model_id,
                        "label": str(m.get("displayName") or model_id),
                        "provider": "gemini",
                        "supports_streaming": True,
                        "context_window": m.get("inputTokenLimit"),
                    }
                )
    else:
        for m in payload.get("data") or []:
            model_id = str(m.get("id") or "").strip()
            if model_id:
                items.append(
                    {
                        "id": model_id,
                        "label": model_id,
                        "provider": provider_type,
                        "supports_streaming": True,
                        "context_window": m.get("context_window"),
                    }
                )
    return sorted(items, key=lambda x: x["id"])


@router.get("/providers")
async def list_providers(
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    providers = (
        await session.execute(
            select(LLMProvider)
            .where(LLMProvider.workspace_id == ctx.workspace_id, LLMProvider.deleted_at.is_(None))
            .order_by(LLMProvider.created_at.desc())
        )
    ).scalars().all()
    return ok_response([_serialize_provider(p) for p in providers])


@router.get("/catalog")
async def get_provider_catalog(
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    """Unified provider dropdown metadata (defaults to local Ollama when reachable)."""
    saved_providers = (
        await session.execute(
            select(LLMProvider).where(
                LLMProvider.workspace_id == ctx.workspace_id, LLMProvider.deleted_at.is_(None)
            )
        )
    ).scalars().all()
    saved_by_type = {p.provider_type: p for p in saved_providers}
    engine_catalog = await request.app.state.ai_client.list_providers(probe_ollama=True)
    engine_by_id = {
        p["id"]: p for p in (engine_catalog.get("providers") if engine_catalog else [])
    }

    default_provider = engine_catalog.get("default_provider") if engine_catalog else None
    merged: list[dict[str, Any]] = []
    for entry in _PROVIDER_CATALOG:
        pid = entry["id"]
        saved = saved_by_type.get(pid)
        eng = engine_by_id.get(pid, {})
        configured = bool(saved is not None or eng.get("configured"))
        if default_provider is None and pid == "ollama" and eng.get("reachable"):
            default_provider = "ollama"
        merged.append(
            {
                **entry,
                "configured": configured,
                "workspace_provider_id": str(saved.id) if saved else None,
                "reachable": eng.get("reachable"),
                "model_count": eng.get("model_count", 0),
                "default_model": eng.get("default_model"),
                "is_default": pid == default_provider,
            }
        )
    if default_provider is None:
        default_provider = next((m["id"] for m in merged if m["configured"] and not m["local"]), "ollama")
    return ok_response({"default_provider": default_provider, "providers": merged})


@router.post("/discover")
async def discover_models(
    payload: DiscoverModelsRequest,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    """Fetch live model list for dropdown selection (supports Ollama auto-discovery & cloud keys)."""
    api_key = (payload.api_key or "").strip()
    base_url = payload.base_url

    if payload.provider_id is not None:
        prov = (
            await session.execute(
                select(LLMProvider).where(
                    LLMProvider.id == payload.provider_id,
                    LLMProvider.workspace_id == ctx.workspace_id,
                    LLMProvider.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if prov is None:
            raise HTTPException(status_code=404, detail="LLM provider not found.")
        base_url = base_url or prov.base_url
        if not api_key:
            cfg = (
                await session.execute(
                    select(LLMConfiguration).where(
                        LLMConfiguration.provider_id == prov.id,
                        LLMConfiguration.workspace_id == ctx.workspace_id,
                        LLMConfiguration.deleted_at.is_(None),
                    )
                )
            ).scalars().first()
            if cfg is not None and cfg.encrypted_api_key is not None:
                key_material = request.app.state.settings.field_encryption_key or request.app.state.settings.jwt_secret
                api_key = decrypt_secret(cfg.encrypted_api_key, key_material)

    # First try via AI Engine when caller supplied no override key and engine is reachable
    if not api_key and payload.provider_id is None:
        engine_res = await request.app.state.ai_client.discover_models(payload.provider, base_url=base_url)
        if engine_res.get("ok"):
            return ok_response(engine_res["data"])

    try:
        url = _models_url_for(payload.provider, base_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not url:
        return ok_response({"provider": payload.provider, "models": [], "error": "No discovery URL available."})

    if payload.provider != "ollama" and not api_key:
        return ok_response(
            {
                "provider": payload.provider,
                "models": [],
                "error_code": "MISSING_CREDENTIALS",
                "error": f"API key required to fetch models for {payload.provider}.",
            }
        )

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(url, headers=_auth_headers(payload.provider, api_key))
        if resp.status_code in {401, 403}:
            return ok_response(
                {
                    "provider": payload.provider,
                    "models": [],
                    "error_code": "AUTH_FAILED",
                    "error": f"Authentication failed (HTTP {resp.status_code}). Check your API key.",
                }
            )
        if resp.status_code == 429:
            return ok_response(
                {
                    "provider": payload.provider,
                    "models": [],
                    "error_code": "RATE_LIMITED",
                    "error": "Provider rate limit exceeded (HTTP 429).",
                }
            )
        if resp.status_code >= 400:
            return ok_response(
                {
                    "provider": payload.provider,
                    "models": [],
                    "error_code": "PROVIDER_ERROR",
                    "error": f"Provider returned HTTP {resp.status_code}.",
                }
            )
        models = _parse_models_payload(payload.provider, resp.json())
        return ok_response({"provider": payload.provider, "models": models})
    except Exception as exc:
        return ok_response(
            {
                "provider": payload.provider,
                "models": [],
                "error_code": "UNREACHABLE",
                "error": f"Could not reach {payload.provider} ({type(exc).__name__}).",
            }
        )


@router.post("/providers", status_code=status.HTTP_201_CREATED)
async def save_provider(
    payload: SaveProviderRequest,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("admin")),
    session: AsyncSession = Depends(get_db),
):
    if payload.base_url and payload.base_url.strip():
        try:
            validate_outbound_url(
                payload.base_url,
                allow_loopback=payload.provider_type in {"ollama", "openai_compatible"},
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    provider = LLMProvider(
        workspace_id=ctx.workspace_id,
        provider_type=payload.provider_type,
        display_name=payload.display_name,
        base_url=payload.base_url,
        is_enabled=payload.is_enabled,
        metadata_json=payload.metadata_json,
    )
    session.add(provider)
    await session.flush()

    created_cfg = None
    if payload.alias and payload.model_name:
        encrypted_key: bytes | None = None
        key_version: str | None = None
        if payload.api_key:
            key_material = request.app.state.settings.field_encryption_key or request.app.state.settings.jwt_secret
            encrypted_key, key_version = encrypt_secret(payload.api_key, key_material)
        created_cfg = LLMConfiguration(
            workspace_id=ctx.workspace_id,
            provider_id=provider.id,
            alias=payload.alias,
            model_name=payload.model_name,
            encrypted_api_key=encrypted_key,
            key_version=key_version,
            temperature_default=payload.temperature_default,
            max_tokens_default=payload.max_tokens_default,
            is_default=payload.is_default,
        )
        session.add(created_cfg)
        await session.flush()

    out = _serialize_provider(provider)
    if created_cfg is not None:
        out["configuration"] = _serialize_config(created_cfg)
    return ok_response(out)


@router.get("")
async def list_models(
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    rows = (
        await session.execute(
            select(LLMConfiguration, LLMProvider)
            .join(LLMProvider, LLMProvider.id == LLMConfiguration.provider_id)
            .where(
                LLMConfiguration.workspace_id == ctx.workspace_id,
                LLMConfiguration.deleted_at.is_(None),
                LLMProvider.deleted_at.is_(None),
            )
            .order_by(LLMConfiguration.created_at.desc())
        )
    ).all()
    configured = [
        {
            **_serialize_config(cfg),
            "provider_type": prov.provider_type,
            "provider_name": prov.display_name,
        }
        for cfg, prov in rows
    ]
    engine_caps = await request.app.state.ai_client.fetch_capabilities()
    return ok_response(
        {
            "workspace_models": configured,
            "platform_runtime": engine_caps if engine_caps is not None else {"status": "unavailable"},
        }
    )


@router.post("/providers/{provider_id}/test")
async def test_provider_connectivity(
    provider_id: uuid.UUID,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("admin")),
    session: AsyncSession = Depends(get_db),
):
    """Perform a real HTTP connectivity & credential check (never fakes success)."""
    provider = (
        await session.execute(
            select(LLMProvider).where(
                LLMProvider.id == provider_id,
                LLMProvider.workspace_id == ctx.workspace_id,
                LLMProvider.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if provider is None:
        raise HTTPException(status_code=404, detail="LLM provider not found.")

    cfg = (
        await session.execute(
            select(LLMConfiguration).where(
                LLMConfiguration.provider_id == provider.id,
                LLMConfiguration.workspace_id == ctx.workspace_id,
                LLMConfiguration.deleted_at.is_(None),
            )
        )
    ).scalars().first()

    try:
        probe_url = _models_url_for(provider.provider_type, provider.base_url)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not probe_url:
        return ok_response(
            {
                "provider_id": str(provider.id),
                "reachable": False,
                "error_code": "NO_PROBE_URL",
                "reason": f"No probe URL configured for provider type '{provider.provider_type}'.",
            }
        )

    api_key = ""
    if cfg is not None and cfg.encrypted_api_key is not None:
        key_material = request.app.state.settings.field_encryption_key or request.app.state.settings.jwt_secret
        try:
            api_key = decrypt_secret(cfg.encrypted_api_key, key_material)
        except Exception:
            return ok_response(
                {
                    "provider_id": str(provider.id),
                    "reachable": False,
                    "error_code": "DECRYPT_FAILED",
                    "reason": "Failed to decrypt stored API key.",
                }
            )
    elif provider.provider_type not in {"ollama", "openai_compatible"}:
        return ok_response(
            {
                "provider_id": str(provider.id),
                "reachable": False,
                "authenticated": False,
                "error_code": "MISSING_CREDENTIALS",
                "reason": "No API key stored for this provider configuration.",
            }
        )

    started = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(probe_url, headers=_auth_headers(provider.provider_type, api_key))
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        if 200 <= resp.status_code < 300:
            models = _parse_models_payload(provider.provider_type, resp.json())
            return ok_response(
                {
                    "provider_id": str(provider.id),
                    "probe_url": probe_url,
                    "reachable": True,
                    "authenticated": True,
                    "http_status": resp.status_code,
                    "model_count": len(models),
                    "latency_ms": latency_ms,
                }
            )
        error_code = (
            "AUTH_FAILED"
            if resp.status_code in {401, 403}
            else ("RATE_LIMITED" if resp.status_code == 429 else "PROVIDER_ERROR")
        )
        return ok_response(
            {
                "provider_id": str(provider.id),
                "probe_url": probe_url,
                "reachable": True,
                "authenticated": resp.status_code not in {401, 403},
                "http_status": resp.status_code,
                "error_code": error_code,
                "latency_ms": latency_ms,
            }
        )
    except Exception as exc:
        latency_ms = round((time.perf_counter() - started) * 1000, 2)
        return ok_response(
            {
                "provider_id": str(provider.id),
                "probe_url": probe_url,
                "reachable": False,
                "error_code": "UNREACHABLE",
                "error": type(exc).__name__,
                "latency_ms": latency_ms,
            }
        )
