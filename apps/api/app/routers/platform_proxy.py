"""Control Plane routes unifying monitoring, marketplace, documents, KG, MCP tools, and conversations."""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from agentforge_common.url_safety import validate_outbound_url
from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, Request, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api_responses import ok_response
from app.models import (
    Agent,
    ApprovalRequest,
    Conversation,
    Execution,
    KnowledgeDocument,
    LLMProvider,
    Message,
    Workflow,
)
from app.security import WorkspaceContext, get_db, require_workspace_role

router = APIRouter(prefix="/v1/workspaces/{workspace_id}", tags=["platform"])


async def _proxy_engine(
    request: Request,
    method: str,
    path: str,
    *,
    ctx: WorkspaceContext,
    scopes: tuple[str, ...] = ("platform:read",),
    json_body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
    files: dict[str, Any] | None = None,
    data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    client = request.app.state.ai_client
    if not client.secret:
        raise HTTPException(
            status_code=503,
            detail="AI engine internal authentication (INTERNAL_SERVICE_SECRET) is not configured.",
        )
    headers = client._headers(
        scopes=scopes,
        tenant_id=str(ctx.workspace_id),
        user_id=str(ctx.user.id),
    )
    try:
        async with httpx.AsyncClient(timeout=client.timeout_seconds) as http:
            resp = await http.request(
                method,
                f"{client.base_url}{path}",
                headers=headers,
                json=json_body,
                params=params,
                files=files,
                data=data,
            )
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"AI engine unreachable ({type(exc).__name__}).") from exc

    if resp.status_code >= 400:
        detail = resp.text[:400]
        try:
            parsed = resp.json()
            detail = str(parsed.get("detail") or detail)
        except Exception:
            pass
        raise HTTPException(status_code=resp.status_code, detail=detail)
    return resp.json()


# ---------------------------------------------------------------------------
# Monitoring & Real Dashboard Metrics (ZERO fake numbers!)
# ---------------------------------------------------------------------------
@router.get("/monitoring/summary")
async def monitoring_summary(
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    ws = ctx.workspace_id
    agents_count = int(
        (await session.execute(select(func.count(Agent.id)).where(Agent.workspace_id == ws, Agent.deleted_at.is_(None)))).scalar_one()
    )
    workflows_count = int(
        (await session.execute(select(func.count(Workflow.id)).where(Workflow.workspace_id == ws, Workflow.deleted_at.is_(None)))).scalar_one()
    )
    docs_count = int(
        (await session.execute(select(func.count(KnowledgeDocument.id)).where(KnowledgeDocument.workspace_id == ws, KnowledgeDocument.deleted_at.is_(None)))).scalar_one()
    )
    providers_count = int(
        (await session.execute(select(func.count(LLMProvider.id)).where(LLMProvider.workspace_id == ws, LLMProvider.deleted_at.is_(None)))).scalar_one()
    )
    pending_approvals = int(
        (await session.execute(select(func.count(ApprovalRequest.id)).where(ApprovalRequest.workspace_id == ws, ApprovalRequest.status == "PENDING"))).scalar_one()
    )
    status_rows = (
        await session.execute(
            select(Execution.status, func.count(Execution.id))
            .where(Execution.workspace_id == ws, Execution.deleted_at.is_(None))
            .group_by(Execution.status)
        )
    ).all()
    by_status = {str(st): int(cnt) for st, cnt in status_rows}
    total_executions = sum(by_status.values())

    token_row = (
        await session.execute(
            select(
                func.coalesce(func.sum(Execution.tokens_prompt), 0),
                func.coalesce(func.sum(Execution.tokens_completion), 0),
                func.coalesce(func.sum(Execution.cost_usd), 0),
            ).where(Execution.workspace_id == ws, Execution.deleted_at.is_(None))
        )
    ).one()

    db_status = await request.app.state.db.ping_status()
    redis_status = request.app.state.redis.ping_status()
    ai_status = await request.app.state.ai_client.check_health()

    return ok_response(
        {
            "counts": {
                "agents": agents_count,
                "workflows": workflows_count,
                "documents": docs_count,
                "providers": providers_count,
                "pending_approvals": pending_approvals,
                "executions_total": total_executions,
            },
            "executions_by_status": by_status,
            "usage": {
                "tokens_prompt": int(token_row[0] or 0),
                "tokens_completion": int(token_row[1] or 0),
                "cost_usd": float(token_row[2] or 0),
            },
            "health": {
                "postgres": db_status,
                "redis": redis_status,
                "ai_engine": ai_status,
            },
        }
    )


# ---------------------------------------------------------------------------
# Agent Marketplace (live built-in registry from AI engine)
# ---------------------------------------------------------------------------
@router.get("/marketplace")
async def get_marketplace(
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
):
    data = await _proxy_engine(request, "GET", "/internal/v1/agents", ctx=ctx, scopes=("agents:read",))
    return ok_response(data.get("agents", []))


# ---------------------------------------------------------------------------
# Conversations & Messages
# ---------------------------------------------------------------------------
@router.get("/conversations")
async def list_conversations(
    limit: int = Query(default=30, ge=1, le=100),
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    rows = (
        await session.execute(
            select(Conversation)
            .where(
                Conversation.workspace_id == ctx.workspace_id,
                Conversation.user_id == str(ctx.user.id),
                Conversation.deleted_at.is_(None),
            )
            .order_by(Conversation.updated_at.desc())
            .limit(limit)
        )
    ).scalars().all()
    return ok_response(
        [
            {
                "id": str(c.id),
                "title": c.title,
                "pinned_agent_id": str(c.pinned_agent_id) if c.pinned_agent_id else None,
                "created_at": c.created_at.isoformat(),
                "updated_at": c.updated_at.isoformat(),
            }
            for c in rows
        ]
    )


@router.get("/conversations/{conversation_id}/messages")
async def list_conversation_messages(
    conversation_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    conv = (
        await session.execute(
            select(Conversation).where(
                Conversation.id == conversation_id,
                Conversation.workspace_id == ctx.workspace_id,
                Conversation.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if conv is None:
        raise HTTPException(status_code=404, detail="Conversation not found.")
    msgs = (
        await session.execute(
            select(Message)
            .where(Message.workspace_id == ctx.workspace_id, Message.conversation_id == conversation_id)
            .order_by(Message.created_at.asc())
        )
    ).scalars().all()
    return ok_response(
        [
            {
                "id": str(m.id),
                "role": m.role,
                "content": m.content,
                "citations": m.citations,
                "execution_id": str(m.execution_id) if m.execution_id else None,
                "created_at": m.created_at.isoformat(),
            }
            for m in msgs
        ]
    )


# ---------------------------------------------------------------------------
# Knowledge Base Documents (Proxy to AI Engine HybridRAGStore + DB records)
# ---------------------------------------------------------------------------
class DocSearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=4000)
    top_k: int = Field(default=5, ge=1, le=20)


_ALLOWED_UPLOAD_EXTS = {".pdf", ".docx", ".txt", ".md", ".markdown"}


@router.post("/documents", status_code=201)
async def upload_knowledge_document(
    request: Request,
    file: UploadFile = File(...),
    visibility: str = Form("private"),
    ctx: WorkspaceContext = Depends(require_workspace_role("builder")),
    session: AsyncSession = Depends(get_db),
):
    if visibility not in {"private", "workspace"}:
        raise HTTPException(status_code=400, detail="visibility must be 'private' or 'workspace'.")
    fname = Path(file.filename or "upload.txt").name
    ext = Path(fname).suffix.lower()
    if ext not in _ALLOWED_UPLOAD_EXTS:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported file extension '{ext}'. Allowed: {sorted(_ALLOWED_UPLOAD_EXTS)}",
        )
    max_bytes = int(request.app.state.settings.max_upload_bytes)
    raw = await file.read(max_bytes + 1)
    if not raw:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")
    if len(raw) > max_bytes:
        raise HTTPException(
            status_code=413,
            detail=f"Uploaded file exceeds maximum allowed size ({max_bytes} bytes).",
        )
    doc_id = uuid.uuid4()
    engine_res = await _proxy_engine(
        request,
        "POST",
        "/internal/v1/documents/upload",
        ctx=ctx,
        scopes=("docs:write",),
        files={"file": (fname, raw, file.content_type or "application/octet-stream")},
        data={
            "workspace_id": str(ctx.workspace_id),
            "owner_user_id": str(ctx.user.id),
            "visibility": visibility,
            "document_id": str(doc_id),
        },
    )
    doc = KnowledgeDocument(
        id=doc_id,
        workspace_id=ctx.workspace_id,
        owner_user_id=str(ctx.user.id),
        visibility=visibility,
        file_name=Path(engine_res.get("file_name", fname)).name,
        mime_type=engine_res.get("mime_type", "application/octet-stream"),
        storage_key=f"{ctx.workspace_id}/{doc_id}/{fname}",
        file_sha256=engine_res.get("file_sha256") or hashlib.sha256(raw).hexdigest(),
        size_bytes=max(1, len(raw)),
        embedding_profile=engine_res.get("embedding_backend", "local_hash"),
        status="ready",
        page_count=engine_res.get("page_count"),
        chunk_count=int(engine_res.get("chunk_count") or 0),
        metadata_json={"vector_backend": engine_res.get("vector_backend"), "kg": engine_res.get("kg")},
    )
    session.add(doc)
    await session.flush()
    return ok_response(engine_res)


@router.get("/documents")
async def list_knowledge_documents(
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    rows = (
        await session.execute(
            select(KnowledgeDocument)
            .where(
                KnowledgeDocument.workspace_id == ctx.workspace_id,
                KnowledgeDocument.deleted_at.is_(None),
            )
            .order_by(KnowledgeDocument.created_at.desc())
        )
    ).scalars().all()
    uid = str(ctx.user.id)
    visible = [d for d in rows if d.visibility == "workspace" or d.owner_user_id == uid]
    return ok_response(
        [
            {
                "id": str(d.id),
                "file_name": d.file_name,
                "visibility": d.visibility,
                "mime_type": d.mime_type,
                "size_bytes": d.size_bytes,
                "page_count": d.page_count,
                "chunk_count": d.chunk_count,
                "status": d.status,
                "embedding_profile": d.embedding_profile,
                "created_at": d.created_at.isoformat(),
            }
            for d in visible
        ]
    )


@router.post("/documents/search")
async def search_knowledge_documents(
    payload: DocSearchBody,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
):
    data = await _proxy_engine(
        request,
        "POST",
        "/internal/v1/documents/search",
        ctx=ctx,
        scopes=("docs:read",),
        json_body={
            "workspace_id": str(ctx.workspace_id),
            "user_id": str(ctx.user.id),
            "query": payload.query,
            "top_k": payload.top_k,
        },
    )
    return ok_response(data)


@router.delete("/documents/{document_id}")
async def delete_knowledge_document(
    document_id: uuid.UUID,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("builder")),
    session: AsyncSession = Depends(get_db),
):
    from datetime import UTC, datetime

    doc = (
        await session.execute(
            select(KnowledgeDocument).where(
                KnowledgeDocument.id == document_id,
                KnowledgeDocument.workspace_id == ctx.workspace_id,
                KnowledgeDocument.deleted_at.is_(None),
            )
        )
    ).scalar_one_or_none()
    if doc is None:
        raise HTTPException(status_code=404, detail="Document not found.")
    if doc.owner_user_id != str(ctx.user.id) and ctx.workspace_role not in {"admin", "owner"}:
        raise HTTPException(status_code=403, detail="Only the owner or admin can delete this document.")
    engine_res = await _proxy_engine(
        request,
        "DELETE",
        f"/internal/v1/documents/{document_id}",
        ctx=ctx,
        scopes=("docs:write",),
        params={"workspace_id": str(ctx.workspace_id)},
    )
    doc.deleted_at = datetime.now(UTC)
    await session.flush()
    return ok_response({"deleted": True, **engine_res})


# ---------------------------------------------------------------------------
# Knowledge Graph Routes
# ---------------------------------------------------------------------------
@router.get("/kg/graph")
async def kg_graph(request: Request, ctx: WorkspaceContext = Depends(require_workspace_role("viewer"))):
    data = await _proxy_engine(
        request,
        "GET",
        "/internal/v1/kg/graph",
        ctx=ctx,
        scopes=("kg:read",),
        params={"workspace_id": str(ctx.workspace_id), "user_id": str(ctx.user.id)},
    )
    return ok_response(data)


@router.get("/kg/entities")
async def kg_entities(
    request: Request,
    q: str = "",
    limit: int = Query(default=30, ge=1, le=100),
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
):
    data = await _proxy_engine(
        request,
        "GET",
        "/internal/v1/kg/entities",
        ctx=ctx,
        scopes=("kg:read",),
        params={"workspace_id": str(ctx.workspace_id), "user_id": str(ctx.user.id), "q": q, "limit": limit},
    )
    return ok_response(data)


@router.get("/kg/path")
async def kg_path(
    source: str,
    target: str,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
):
    data = await _proxy_engine(
        request,
        "GET",
        "/internal/v1/kg/path",
        ctx=ctx,
        scopes=("kg:read",),
        params={
            "workspace_id": str(ctx.workspace_id),
            "user_id": str(ctx.user.id),
            "source": source,
            "target": target,
        },
    )
    return ok_response(data)


# ---------------------------------------------------------------------------
# MCP Servers & Tools Routes
# ---------------------------------------------------------------------------
class MCPServerCreateBody(BaseModel):
    server_id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=160)
    transport: str = "streamable_http"
    endpoint_or_command: str = Field(min_length=1)
    default_risk_level: str = "medium"
    require_approval_by_default: bool = True


class ToolExecBody(BaseModel):
    arguments: dict[str, Any] = Field(default_factory=dict)
    approval_id: uuid.UUID | None = None
    approved: bool = False  # Ignored unless verified by an APPROVED ApprovalRequest row!


@router.get("/tools")
async def list_tools(request: Request, ctx: WorkspaceContext = Depends(require_workspace_role("viewer"))):
    data = await _proxy_engine(request, "GET", "/internal/v1/tools", ctx=ctx, scopes=("tools:read",))
    return ok_response(data.get("tools", []))


@router.get("/mcp/servers")
async def list_mcp_servers(request: Request, ctx: WorkspaceContext = Depends(require_workspace_role("viewer"))):
    data = await _proxy_engine(request, "GET", "/internal/v1/mcp/servers", ctx=ctx, scopes=("mcp:read",))
    return ok_response(data.get("servers", []))


@router.post("/mcp/servers", status_code=201)
async def register_mcp_server(
    payload: MCPServerCreateBody,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("admin")),
):
    if payload.transport == "streamable_http":
        try:
            validate_outbound_url(payload.endpoint_or_command, allow_loopback=True)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    data = await _proxy_engine(
        request,
        "POST",
        "/internal/v1/mcp/servers",
        ctx=ctx,
        scopes=("mcp:manage",),
        json_body=payload.model_dump(),
    )
    return ok_response(data)


@router.post("/mcp/servers/{server_id}/discover")
async def discover_mcp_server_tools(
    server_id: str,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("admin")),
):
    data = await _proxy_engine(
        request,
        "POST",
        f"/internal/v1/mcp/servers/{server_id}/discover",
        ctx=ctx,
        scopes=("mcp:manage",),
    )
    return ok_response(data)


@router.post("/tools/{tool_name}/execute")
async def execute_tool_route(
    tool_name: str,
    payload: ToolExecBody,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("builder")),
    session: AsyncSession = Depends(get_db),
):
    # Never trust a raw client-supplied `approved: true` boolean — verify an actual APPROVED record!
    verified_approval = False
    if payload.approval_id is not None:
        ap = (
            await session.execute(
                select(ApprovalRequest).where(
                    ApprovalRequest.id == payload.approval_id,
                    ApprovalRequest.workspace_id == ctx.workspace_id,
                )
            )
        ).scalar_one_or_none()
        if ap is None:
            raise HTTPException(status_code=404, detail="Referenced approval request not found.")
        if ap.status != "APPROVED":
            raise HTTPException(status_code=409, detail=f"Approval request is {ap.status}, not APPROVED.")
        exp = ap.expires_at if ap.expires_at.tzinfo is not None else ap.expires_at.replace(tzinfo=UTC)
        if exp <= datetime.now(UTC):
            raise HTTPException(status_code=410, detail="Approval request has expired.")
        verified_approval = True

    data = await _proxy_engine(
        request,
        "POST",
        f"/internal/v1/tools/{tool_name}/execute",
        ctx=ctx,
        scopes=("tools:execute",),
        json_body={
            "arguments": payload.arguments,
            "workspace_id": str(ctx.workspace_id),
            "user_id": str(ctx.user.id),
            "approved": verified_approval,
        },
    )
    return ok_response(data)
