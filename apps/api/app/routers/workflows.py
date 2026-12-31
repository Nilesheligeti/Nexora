"""Workflow management routes (CRUD, atomic graph save, DAG validation)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, Field
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api_responses import ok_response, page_response
from app.models import Agent, Workflow, WorkflowEdge, WorkflowNode
from app.repositories import WorkflowRepository
from app.schemas import PageParams, WorkflowCreate
from app.security import WorkspaceContext, get_db, require_workspace_role
from app.workflow_validator import EdgeInput, NodeInput, validate_workflow_graph

router = APIRouter(prefix="/v1/workspaces/{workspace_id}/workflows", tags=["workflows"])


class WorkflowUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    description: str | None = None
    status: Literal["draft", "active", "archived"] | None = None
    settings: dict[str, Any] | None = None


class GraphNodeDTO(BaseModel):
    node_key: str = Field(min_length=1, max_length=80)
    node_type: Literal[
        "start", "end", "agent", "supervisor", "router", "tool", "rag", "kg", "hitl_gate", "verifier"
    ]
    label: str = Field(min_length=1, max_length=160)
    agent_id: uuid.UUID | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    position_x: float = 0.0
    position_y: float = 0.0


class GraphEdgeDTO(BaseModel):
    edge_key: str = Field(min_length=1, max_length=80)
    source_key: str = Field(min_length=1, max_length=80)
    target_key: str = Field(min_length=1, max_length=80)
    condition_expression: str | None = None
    label: str = ""
    priority: int = 0


class SaveGraphRequest(BaseModel):
    nodes: list[GraphNodeDTO]
    edges: list[GraphEdgeDTO] = Field(default_factory=list)


def _serialize_workflow(wf: Workflow) -> dict[str, Any]:
    return {
        "id": str(wf.id),
        "workspace_id": str(wf.workspace_id),
        "slug": wf.slug,
        "name": wf.name,
        "description": wf.description,
        "status": wf.status,
        "version_number": wf.version_number,
        "settings": wf.settings,
        "created_by": wf.created_by,
        "created_at": wf.created_at.isoformat(),
        "updated_at": wf.updated_at.isoformat(),
    }


def _serialize_validation(res) -> dict[str, Any]:
    return {
        "valid": res.valid,
        "node_count": res.node_count,
        "edge_count": res.edge_count,
        "errors": [{"code": e.code, "message": e.message, "severity": e.severity} for e in res.errors],
        "warnings": [{"code": w.code, "message": w.message, "severity": w.severity} for w in res.warnings],
    }


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_workflow(
    payload: WorkflowCreate,
    ctx: WorkspaceContext = Depends(require_workspace_role("builder")),
    session: AsyncSession = Depends(get_db),
):
    wf_input = payload.model_copy(update={"created_by": str(ctx.user.id)})
    wf = await WorkflowRepository(session).create(ctx.workspace_id, wf_input)
    return ok_response(_serialize_workflow(wf))


@router.get("")
async def list_workflows(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    page = await WorkflowRepository(session).list_page(ctx.workspace_id, PageParams(limit=limit, offset=offset))
    return page_response(
        [_serialize_workflow(wf) for wf in page.items], total=page.total, limit=page.limit, offset=page.offset
    )


@router.get("/{workflow_id}")
async def get_workflow(
    workflow_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    wf = await WorkflowRepository(session).get_by_id(ctx.workspace_id, workflow_id)
    if wf is None:
        raise HTTPException(status_code=404, detail="Workflow not found.")
    nodes = (
        await session.execute(
            select(WorkflowNode).where(
                WorkflowNode.workspace_id == ctx.workspace_id, WorkflowNode.workflow_id == wf.id
            )
        )
    ).scalars().all()
    edges = (
        await session.execute(
            select(WorkflowEdge).where(
                WorkflowEdge.workspace_id == ctx.workspace_id, WorkflowEdge.workflow_id == wf.id
            )
        )
    ).scalars().all()
    node_id_to_key = {n.id: n.node_key for n in nodes}

    data = _serialize_workflow(wf)
    data["nodes"] = [
        {
            "id": str(n.id),
            "node_key": n.node_key,
            "node_type": n.node_type,
            "label": n.label,
            "agent_id": str(n.agent_id) if n.agent_id else None,
            "config": n.config,
            "position_x": n.position_x,
            "position_y": n.position_y,
        }
        for n in nodes
    ]
    data["edges"] = [
        {
            "id": str(e.id),
            "edge_key": e.edge_key,
            "source_key": node_id_to_key.get(e.source_node_id, ""),
            "target_key": node_id_to_key.get(e.target_node_id, ""),
            "condition_expression": e.condition_expression,
            "label": e.label,
            "priority": e.priority,
        }
        for e in edges
    ]
    return ok_response(data)


@router.patch("/{workflow_id}")
async def update_workflow(
    workflow_id: uuid.UUID,
    payload: WorkflowUpdateRequest,
    ctx: WorkspaceContext = Depends(require_workspace_role("builder")),
    session: AsyncSession = Depends(get_db),
):
    wf = await WorkflowRepository(session).get_by_id(ctx.workspace_id, workflow_id)
    if wf is None:
        raise HTTPException(status_code=404, detail="Workflow not found.")
    for field in ("name", "description", "status", "settings"):
        val = getattr(payload, field)
        if val is not None:
            setattr(wf, field, val)
    await session.flush()
    return ok_response(_serialize_workflow(wf))


@router.delete("/{workflow_id}")
async def delete_workflow(
    workflow_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_workspace_role("admin")),
    session: AsyncSession = Depends(get_db),
):
    deleted = await WorkflowRepository(session).soft_delete(ctx.workspace_id, workflow_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Workflow not found.")
    return ok_response({"id": str(workflow_id), "deleted": True})


@router.put("/{workflow_id}/graph")
async def save_workflow_graph(
    workflow_id: uuid.UUID,
    payload: SaveGraphRequest,
    ctx: WorkspaceContext = Depends(require_workspace_role("builder")),
    session: AsyncSession = Depends(get_db),
):
    wf = await WorkflowRepository(session).get_by_id(ctx.workspace_id, workflow_id)
    if wf is None:
        raise HTTPException(status_code=404, detail="Workflow not found.")

    known_agent_ids = set(
        (
            await session.execute(
                select(Agent.id).where(Agent.workspace_id == ctx.workspace_id, Agent.deleted_at.is_(None))
            )
        ).scalars().all()
    )
    validation = validate_workflow_graph(
        [NodeInput(n.node_key, n.node_type, n.label, n.agent_id) for n in payload.nodes],
        [EdgeInput(e.edge_key, e.source_key, e.target_key) for e in payload.edges],
        known_agent_ids=known_agent_ids,
    )
    if not validation.valid:
        raise HTTPException(
            status_code=400,
            detail=_serialize_validation(validation),
        )

    # Atomic replace inside current transaction
    await session.execute(
        delete(WorkflowEdge).where(WorkflowEdge.workspace_id == ctx.workspace_id, WorkflowEdge.workflow_id == wf.id)
    )
    await session.execute(
        delete(WorkflowNode).where(WorkflowNode.workspace_id == ctx.workspace_id, WorkflowNode.workflow_id == wf.id)
    )
    await session.flush()

    key_to_node_id: dict[str, uuid.UUID] = {}
    for n in payload.nodes:
        node = WorkflowNode(
            workspace_id=ctx.workspace_id,
            workflow_id=wf.id,
            node_key=n.node_key,
            node_type=n.node_type,
            label=n.label,
            agent_id=n.agent_id,
            config=n.config,
            position_x=n.position_x,
            position_y=n.position_y,
        )
        session.add(node)
        await session.flush()
        key_to_node_id[n.node_key] = node.id

    for e in payload.edges:
        session.add(
            WorkflowEdge(
                workspace_id=ctx.workspace_id,
                workflow_id=wf.id,
                edge_key=e.edge_key,
                source_node_id=key_to_node_id[e.source_key],
                target_node_id=key_to_node_id[e.target_key],
                condition_expression=e.condition_expression,
                label=e.label,
                priority=e.priority,
            )
        )
    wf.version_number += 1
    await session.flush()

    return ok_response(
        {
            "workflow_id": str(wf.id),
            "version_number": wf.version_number,
            "validation": _serialize_validation(validation),
        }
    )


@router.post("/{workflow_id}/validate")
async def validate_workflow(
    workflow_id: uuid.UUID,
    payload: SaveGraphRequest | None = None,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    wf = await WorkflowRepository(session).get_by_id(ctx.workspace_id, workflow_id)
    if wf is None:
        raise HTTPException(status_code=404, detail="Workflow not found.")

    known_agent_ids = set(
        (
            await session.execute(
                select(Agent.id).where(Agent.workspace_id == ctx.workspace_id, Agent.deleted_at.is_(None))
            )
        ).scalars().all()
    )

    if payload is not None:
        node_inputs = [NodeInput(n.node_key, n.node_type, n.label, n.agent_id) for n in payload.nodes]
        edge_inputs = [EdgeInput(e.edge_key, e.source_key, e.target_key) for e in payload.edges]
    else:
        nodes = (
            await session.execute(
                select(WorkflowNode).where(
                    WorkflowNode.workspace_id == ctx.workspace_id, WorkflowNode.workflow_id == wf.id
                )
            )
        ).scalars().all()
        edges = (
            await session.execute(
                select(WorkflowEdge).where(
                    WorkflowEdge.workspace_id == ctx.workspace_id, WorkflowEdge.workflow_id == wf.id
                )
            )
        ).scalars().all()
        node_id_to_key = {n.id: n.node_key for n in nodes}
        node_inputs = [NodeInput(n.node_key, n.node_type, n.label, n.agent_id) for n in nodes]
        edge_inputs = [
            EdgeInput(e.edge_key, node_id_to_key.get(e.source_node_id, ""), node_id_to_key.get(e.target_node_id, ""))
            for e in edges
        ]

    res = validate_workflow_graph(node_inputs, edge_inputs, known_agent_ids=known_agent_ids)
    return ok_response(_serialize_validation(res))
