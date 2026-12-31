"""Agent management routes (CRUD, duplicate, immutable version management)."""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api_responses import ok_response, page_response
from app.models import Agent, AgentConfiguration, AgentVersion, LLMConfiguration
from app.repositories import AgentRepository, NotFoundError
from app.schemas import AgentConfigInput, AgentCreate, PageParams
from app.security import WorkspaceContext, get_db, require_workspace_role

router = APIRouter(prefix="/v1/workspaces/{workspace_id}/agents", tags=["agents"])


class AgentUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    description: str | None = None
    agent_type: Literal["specialist", "supervisor", "router", "custom"] | None = None
    status: Literal["draft", "active", "archived"] | None = None
    configuration: AgentConfigInput | None = None
    change_note: str = "Updated via API"


class AgentDuplicateRequest(BaseModel):
    slug: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,98}[a-z0-9]$")
    name: str = Field(min_length=2, max_length=160)


class PublishVersionRequest(BaseModel):
    configuration: AgentConfigInput
    change_note: str = ""


def _serialize_agent(agent: Agent, config: AgentConfiguration | None = None) -> dict:
    data = {
        "id": str(agent.id),
        "workspace_id": str(agent.workspace_id),
        "slug": agent.slug,
        "name": agent.name,
        "description": agent.description,
        "agent_type": agent.agent_type,
        "status": agent.status,
        "active_version_id": str(agent.active_version_id) if agent.active_version_id else None,
        "created_by": agent.created_by,
        "created_at": agent.created_at.isoformat(),
        "updated_at": agent.updated_at.isoformat(),
    }
    if config is not None:
        data["configuration"] = {
            "llm_configuration_id": str(config.llm_configuration_id) if config.llm_configuration_id else None,
            "system_prompt": config.system_prompt,
            "temperature": config.temperature,
            "max_steps": config.max_steps,
            "tool_ids": config.tool_ids,
            "rag_config": config.rag_config,
            "hitl_policy": config.hitl_policy,
            "grounding_enabled": config.grounding_enabled,
            "output_schema": config.output_schema,
        }
    return data


def _serialize_version(v: AgentVersion) -> dict:
    return {
        "id": str(v.id),
        "agent_id": str(v.agent_id),
        "version_number": v.version_number,
        "snapshot": v.snapshot,
        "checksum": v.checksum,
        "change_note": v.change_note,
        "created_by": v.created_by,
        "created_at": v.created_at.isoformat(),
    }


async def _validate_llm_config_in_workspace(
    session: AsyncSession, workspace_id: uuid.UUID, config_id: uuid.UUID | None
) -> None:
    if config_id is None:
        return
    exists = (
        await session.execute(
            select(LLMConfiguration.id).where(
                LLMConfiguration.id == config_id,
                LLMConfiguration.workspace_id == workspace_id,
                LLMConfiguration.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if exists is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Referenced LLM configuration was not found in this workspace.",
        )


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_agent(
    payload: AgentCreate,
    ctx: WorkspaceContext = Depends(require_workspace_role("builder")),
    session: AsyncSession = Depends(get_db),
):
    await _validate_llm_config_in_workspace(
        session, ctx.workspace_id, payload.configuration.llm_configuration_id
    )
    repo = AgentRepository(session)
    agent_input = payload.model_copy(update={"created_by": str(ctx.user.id)})
    agent, config, version = await repo.create_with_initial_version(ctx.workspace_id, agent_input)
    result = _serialize_agent(agent, config)
    result["active_version"] = _serialize_version(version)
    return ok_response(result)


@router.get("")
async def list_agents(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    page = await AgentRepository(session).list_page(ctx.workspace_id, PageParams(limit=limit, offset=offset))
    return page_response(
        [_serialize_agent(a) for a in page.items], total=page.total, limit=page.limit, offset=page.offset
    )


@router.get("/{agent_id}")
async def get_agent(
    agent_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    agent = await AgentRepository(session).get_by_id(ctx.workspace_id, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    config = (
        await session.execute(
            select(AgentConfiguration).where(
                AgentConfiguration.workspace_id == ctx.workspace_id,
                AgentConfiguration.agent_id == agent.id,
            )
        )
    ).scalar_one_or_none()
    data = _serialize_agent(agent, config)
    if agent.active_version_id:
        version = (
            await session.execute(
                select(AgentVersion).where(
                    AgentVersion.id == agent.active_version_id,
                    AgentVersion.workspace_id == ctx.workspace_id,
                )
            )
        ).scalar_one_or_none()
        if version is not None:
            data["active_version"] = _serialize_version(version)
    return ok_response(data)


@router.patch("/{agent_id}")
async def update_agent(
    agent_id: uuid.UUID,
    payload: AgentUpdateRequest,
    ctx: WorkspaceContext = Depends(require_workspace_role("builder")),
    session: AsyncSession = Depends(get_db),
):
    repo = AgentRepository(session)
    agent = await repo.get_by_id(ctx.workspace_id, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")

    for field in ("name", "description", "agent_type", "status"):
        val = getattr(payload, field)
        if val is not None:
            setattr(agent, field, val)
    await session.flush()

    version_data = None
    if payload.configuration is not None:
        await _validate_llm_config_in_workspace(
            session, ctx.workspace_id, payload.configuration.llm_configuration_id
        )
        version = await repo.publish_version(
            ctx.workspace_id,
            agent.id,
            payload.configuration,
            change_note=payload.change_note,
            created_by=str(ctx.user.id),
        )
        version_data = _serialize_version(version)

    config = (
        await session.execute(
            select(AgentConfiguration).where(
                AgentConfiguration.workspace_id == ctx.workspace_id,
                AgentConfiguration.agent_id == agent.id,
            )
        )
    ).scalar_one_or_none()
    result = _serialize_agent(agent, config)
    if version_data:
        result["active_version"] = version_data
    return ok_response(result)


@router.delete("/{agent_id}")
async def delete_agent(
    agent_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_workspace_role("admin")),
    session: AsyncSession = Depends(get_db),
):
    deleted = await AgentRepository(session).soft_delete(ctx.workspace_id, agent_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Agent not found.")
    return ok_response({"id": str(agent_id), "deleted": True})


@router.post("/{agent_id}/duplicate", status_code=status.HTTP_201_CREATED)
async def duplicate_agent(
    agent_id: uuid.UUID,
    payload: AgentDuplicateRequest,
    ctx: WorkspaceContext = Depends(require_workspace_role("builder")),
    session: AsyncSession = Depends(get_db),
):
    repo = AgentRepository(session)
    source = await repo.get_by_id(ctx.workspace_id, agent_id)
    if source is None:
        raise HTTPException(status_code=404, detail="Source agent not found.")
    source_cfg = (
        await session.execute(
            select(AgentConfiguration).where(
                AgentConfiguration.workspace_id == ctx.workspace_id,
                AgentConfiguration.agent_id == source.id,
            )
        )
    ).scalar_one_or_none()
    if source_cfg is None:
        raise HTTPException(status_code=409, detail="Source agent has no configuration to duplicate.")

    clone_payload = AgentCreate(
        slug=payload.slug,
        name=payload.name,
        description=source.description,
        agent_type=source.agent_type,  # type: ignore[arg-type]
        status="draft",
        created_by=str(ctx.user.id),
        configuration=AgentConfigInput(
            llm_configuration_id=source_cfg.llm_configuration_id,
            system_prompt=source_cfg.system_prompt,
            temperature=source_cfg.temperature,
            max_steps=source_cfg.max_steps,
            tool_ids=list(source_cfg.tool_ids),
            rag_config=dict(source_cfg.rag_config),
            hitl_policy=dict(source_cfg.hitl_policy),
            grounding_enabled=source_cfg.grounding_enabled,
            output_schema=source_cfg.output_schema,
        ),
    )
    cloned, cfg, ver = await repo.create_with_initial_version(ctx.workspace_id, clone_payload)
    out = _serialize_agent(cloned, cfg)
    out["active_version"] = _serialize_version(ver)
    out["duplicated_from"] = str(source.id)
    return ok_response(out)


@router.get("/{agent_id}/versions")
async def list_agent_versions(
    agent_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    agent = await AgentRepository(session).get_by_id(ctx.workspace_id, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    versions = (
        await session.execute(
            select(AgentVersion)
            .where(AgentVersion.workspace_id == ctx.workspace_id, AgentVersion.agent_id == agent_id)
            .order_by(AgentVersion.version_number.desc())
        )
    ).scalars().all()
    return ok_response([_serialize_version(v) for v in versions])


@router.post("/{agent_id}/versions", status_code=status.HTTP_201_CREATED)
async def publish_agent_version(
    agent_id: uuid.UUID,
    payload: PublishVersionRequest,
    ctx: WorkspaceContext = Depends(require_workspace_role("builder")),
    session: AsyncSession = Depends(get_db),
):
    await _validate_llm_config_in_workspace(
        session, ctx.workspace_id, payload.configuration.llm_configuration_id
    )
    try:
        version = await AgentRepository(session).publish_version(
            ctx.workspace_id,
            agent_id,
            payload.configuration,
            change_note=payload.change_note,
            created_by=str(ctx.user.id),
        )
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return ok_response(_serialize_version(version))


@router.post("/{agent_id}/versions/{version_id}/activate")
async def activate_agent_version(
    agent_id: uuid.UUID,
    version_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_workspace_role("builder")),
    session: AsyncSession = Depends(get_db),
):
    agent = await AgentRepository(session).get_by_id(ctx.workspace_id, agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found.")
    version = (
        await session.execute(
            select(AgentVersion).where(
                AgentVersion.id == version_id,
                AgentVersion.workspace_id == ctx.workspace_id,
                AgentVersion.agent_id == agent_id,
            )
        )
    ).scalar_one_or_none()
    if version is None:
        raise HTTPException(status_code=404, detail="Agent version not found.")

    agent.active_version_id = version.id
    cfg = (
        await session.execute(
            select(AgentConfiguration).where(
                AgentConfiguration.workspace_id == ctx.workspace_id,
                AgentConfiguration.agent_id == agent_id,
            )
        )
    ).scalar_one_or_none()
    if cfg is not None:
        snap = version.snapshot
        cfg.system_prompt = snap.get("system_prompt", cfg.system_prompt)
        cfg.temperature = float(snap.get("temperature", cfg.temperature))
        cfg.max_steps = int(snap.get("max_steps", cfg.max_steps))
        cfg.tool_ids = list(snap.get("tool_ids", cfg.tool_ids))
        cfg.rag_config = dict(snap.get("rag_config", cfg.rag_config))
        cfg.hitl_policy = dict(snap.get("hitl_policy", cfg.hitl_policy))
        cfg.grounding_enabled = bool(snap.get("grounding_enabled", cfg.grounding_enabled))
        cfg.output_schema = snap.get("output_schema")
    await session.flush()
    return ok_response({"agent_id": str(agent.id), "active_version_id": str(version.id), "version_number": version.version_number})
