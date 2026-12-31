"""Execution management routes (start, status, logs, cancel, history)."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import jwt
from agentforge_common.logging import get_correlation_id
from fastapi import APIRouter, Depends, HTTPException, Query, Request, WebSocket, WebSocketDisconnect, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api_responses import ok_response, page_response
from app.execution_sync import apply_engine_result
from app.models import (
    Agent,
    Conversation,
    Execution,
    ExecutionLog,
    Message,
    User,
    Workflow,
    Workspace,
    WorkspaceMember,
)
from app.repositories import ExecutionRepository
from app.schemas import ExecutionCreate, PageParams
from app.security import WorkspaceContext, decode_access_token, get_db, require_workspace_role

router = APIRouter(prefix="/v1/workspaces/{workspace_id}/executions", tags=["executions"])


class StartExecutionRequest(BaseModel):
    input_query: str = Field(min_length=1, max_length=20_000)
    workflow_id: uuid.UUID | None = None
    agent_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    options: dict[str, Any] = Field(default_factory=dict)


def _serialize_execution(ex: Execution) -> dict[str, Any]:
    return {
        "id": str(ex.id),
        "workspace_id": str(ex.workspace_id),
        "workflow_id": str(ex.workflow_id) if ex.workflow_id else None,
        "agent_id": str(ex.agent_id) if ex.agent_id else None,
        "agent_version_id": str(ex.agent_version_id) if ex.agent_version_id else None,
        "conversation_id": str(ex.conversation_id) if ex.conversation_id else None,
        "user_id": ex.user_id,
        "status": ex.status,
        "input_query": ex.input_query,
        "output_text": ex.output_text,
        "state_snapshot": ex.state_snapshot,
        "checkpoint_ref": ex.checkpoint_ref,
        "route": ex.route,
        "grounding_action": ex.grounding_action,
        "evaluation_score": ex.evaluation_score,
        "tokens_prompt": ex.tokens_prompt,
        "tokens_completion": ex.tokens_completion,
        "cost_usd": float(ex.cost_usd),
        "error_code": ex.error_code,
        "error_message": ex.error_message,
        "correlation_id": ex.correlation_id,
        "started_at": ex.started_at.isoformat() if ex.started_at else None,
        "completed_at": ex.completed_at.isoformat() if ex.completed_at else None,
        "created_at": ex.created_at.isoformat(),
        "updated_at": ex.updated_at.isoformat(),
    }


@router.post("", status_code=status.HTTP_202_ACCEPTED)
async def start_execution(
    payload: StartExecutionRequest,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    # Validate referenced agent / workflow / conversation belong to workspace
    agent_version_id: uuid.UUID | None = None
    if payload.agent_id is not None:
        agent = (
            await session.execute(
                select(Agent).where(
                    Agent.id == payload.agent_id,
                    Agent.workspace_id == ctx.workspace_id,
                    Agent.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if agent is None:
            raise HTTPException(status_code=404, detail="Agent not found in this workspace.")
        agent_version_id = agent.active_version_id

    if payload.workflow_id is not None:
        wf = (
            await session.execute(
                select(Workflow).where(
                    Workflow.id == payload.workflow_id,
                    Workflow.workspace_id == ctx.workspace_id,
                    Workflow.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if wf is None:
            raise HTTPException(status_code=404, detail="Workflow not found in this workspace.")

    conversation_id = payload.conversation_id
    if conversation_id is not None:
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
            raise HTTPException(status_code=404, detail="Conversation not found in this workspace.")
    else:
        conv = Conversation(
            workspace_id=ctx.workspace_id,
            user_id=str(ctx.user.id),
            title=payload.input_query[:80],
            pinned_agent_id=payload.agent_id,
            pinned_workflow_id=payload.workflow_id,
        )
        session.add(conv)
        await session.flush()
        conversation_id = conv.id

    repo = ExecutionRepository(session)
    execution = await repo.create(
        ctx.workspace_id,
        ExecutionCreate(
            user_id=str(ctx.user.id),
            input_query=payload.input_query,
            workflow_id=payload.workflow_id,
            agent_id=payload.agent_id,
            agent_version_id=agent_version_id,
            conversation_id=conversation_id,
            correlation_id=get_correlation_id(),
            state_snapshot={"options": payload.options},
        ),
    )
    session.add(
        Message(
            workspace_id=ctx.workspace_id,
            conversation_id=conversation_id,
            execution_id=execution.id,
            role="user",
            content=payload.input_query,
        )
    )
    await repo.append_event(
        ctx.workspace_id,
        execution.id,
        event_type="execution.queued",
        payload={"query_length": len(payload.input_query)},
    )
    await repo.append_log(
        ctx.workspace_id,
        execution.id,
        level="INFO",
        message="Execution persisted and queued for AI engine dispatch.",
    )

    dispatch = await request.app.state.ai_client.start_execution(
        workspace_id=str(ctx.workspace_id),
        user_id=str(ctx.user.id),
        run_id=str(execution.id),
        payload={
            "run_id": str(execution.id),
            "workspace_id": str(ctx.workspace_id),
            "user_id": str(ctx.user.id),
            "conversation_id": str(conversation_id),
            "input_query": payload.input_query,
            "workflow_id": str(payload.workflow_id) if payload.workflow_id else None,
            "agent_id": str(payload.agent_id) if payload.agent_id else None,
            "agent_version_id": str(agent_version_id) if agent_version_id else None,
            "options": payload.options,
        },
    )

    if dispatch.get("ok"):
        await repo.update_state(ctx.workspace_id, execution.id, status="RUNNING")
        await repo.append_event(ctx.workspace_id, execution.id, event_type="execution.started", payload={})
        await repo.append_log(ctx.workspace_id, execution.id, level="INFO", message="Dispatched to AI engine.")
        engine_data = dispatch.get("data") or {}
        sync_meta = await apply_engine_result(
            session,
            repo,
            execution,
            engine_data,
            workspace_id=ctx.workspace_id,
            user_id=str(ctx.user.id),
            is_resume=False,
        )
        serialized = _serialize_execution(execution)
        serialized["citations"] = sync_meta["citations"]
        if sync_meta["approval"] is not None:
            serialized["pending_approval"] = sync_meta["approval"]
        return ok_response(serialized)

    # Honest failure reporting — never fake a successful run when AI engine cannot execute it.
    error_code = str(dispatch.get("error_code") or "AI_ENGINE_UNAVAILABLE")
    detail = str(dispatch.get("detail") or "AI execution runtime could not accept the run.")
    await repo.update_state(
        ctx.workspace_id,
        execution.id,
        status="FAILED",
        error_code=error_code,
        error_message=detail,
    )
    await repo.append_event(
        ctx.workspace_id,
        execution.id,
        event_type="execution.failed",
        payload={"error_code": error_code, "detail": detail},
    )
    await repo.append_log(ctx.workspace_id, execution.id, level="ERROR", message=f"Dispatch failed: {error_code} - {detail}")
    await session.commit()
    raise HTTPException(
        status_code=503,
        detail={
            "error_code": error_code,
            "message": f"AI engine dispatch failed ({detail}). Execution record persisted as FAILED.",
            "execution_id": str(execution.id),
        },
    )


@router.get("")
async def list_executions(
    status_filter: str | None = Query(default=None, alias="status"),
    agent_id: uuid.UUID | None = Query(default=None),
    workflow_id: uuid.UUID | None = Query(default=None),
    conversation_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    stmt = select(Execution).where(Execution.workspace_id == ctx.workspace_id, Execution.deleted_at.is_(None))
    if status_filter:
        stmt = stmt.where(Execution.status == status_filter)
    if agent_id:
        stmt = stmt.where(Execution.agent_id == agent_id)
    if workflow_id:
        stmt = stmt.where(Execution.workflow_id == workflow_id)
    if conversation_id:
        stmt = stmt.where(Execution.conversation_id == conversation_id)

    total = int((await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one())
    items = (
        await session.execute(stmt.order_by(Execution.created_at.desc()).limit(limit).offset(offset))
    ).scalars().all()
    return page_response([_serialize_execution(e) for e in items], total=total, limit=limit, offset=offset)


@router.get("/{execution_id}")
async def get_execution(
    execution_id: uuid.UUID,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    repo = ExecutionRepository(session)
    execution = await repo.get_by_id(ctx.workspace_id, execution_id)
    if execution is None:
        raise HTTPException(status_code=404, detail="Execution not found.")
    events = await repo.list_events(ctx.workspace_id, execution_id, limit=200)
    data = _serialize_execution(execution)
    data["events"] = [
        {
            "id": str(ev.id),
            "sequence_no": ev.sequence_no,
            "event_type": ev.event_type,
            "node_key": ev.node_key,
            "payload": ev.payload,
            "occurred_at": ev.occurred_at.isoformat(),
        }
        for ev in events
    ]
    return ok_response(data)


@router.get("/{execution_id}/events")
async def stream_execution_events(
    execution_id: uuid.UUID,
    request: Request,
    after_seq: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    """Stream persisted execution events as SSE (supports Last-Event-ID replay)."""
    import json

    repo = ExecutionRepository(session)
    execution = await repo.get_by_id(ctx.workspace_id, execution_id)
    if execution is None:
        raise HTTPException(status_code=404, detail="Execution not found.")

    header_id = request.headers.get("Last-Event-ID", "").strip()
    start_seq = int(header_id) if header_id.isdigit() else after_seq
    events = await repo.list_events(ctx.workspace_id, execution_id, after_sequence=start_seq, limit=500)

    async def _sse():
        for ev in events:
            payload = json.dumps(
                {
                    "execution_id": str(execution_id),
                    "sequence_no": ev.sequence_no,
                    "event_type": ev.event_type,
                    "node_key": ev.node_key,
                    "payload": ev.payload,
                    "occurred_at": ev.occurred_at.isoformat(),
                }
            )
            yield f"id: {ev.sequence_no}\nevent: {ev.event_type}\ndata: {payload}\n\n"

    return StreamingResponse(_sse(), media_type="text/event-stream")


@router.websocket("/{execution_id}/ws")
async def execution_websocket(
    websocket: WebSocket,
    workspace_id: uuid.UUID,
    execution_id: uuid.UUID,
    token: str = Query(default=""),
    after_seq: int = Query(default=0, ge=0),
):
    """Real-time WebSocket stream for persisted execution events with replay and terminal close."""
    raw_token = token.strip()
    if not raw_token:
        auth_header = websocket.headers.get("authorization", "")
        if auth_header.lower().startswith("bearer "):
            raw_token = auth_header[7:].strip()

    settings = websocket.app.state.settings
    if not raw_token:
        await websocket.close(code=4401, reason="Missing authentication token.")
        return
    try:
        claims = decode_access_token(settings, raw_token)
        user_id = uuid.UUID(str(claims["sub"]))
    except (jwt.PyJWTError, ValueError):
        await websocket.close(code=4401, reason="Invalid or expired token.")
        return

    async with websocket.app.state.db.session_scope() as session:
        user = (
            await session.execute(
                select(User).where(User.id == user_id, User.deleted_at.is_(None), User.is_active.is_(True))
            )
        ).scalar_one_or_none()
        if user is None:
            await websocket.close(code=4401, reason="User not found or inactive.")
            return
        ws = (
            await session.execute(
                select(Workspace).where(Workspace.id == workspace_id, Workspace.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
        if ws is None:
            await websocket.close(code=4404, reason="Workspace not found.")
            return
        if user.role != "superadmin":
            member = (
                await session.execute(
                    select(WorkspaceMember).where(
                        WorkspaceMember.workspace_id == workspace_id,
                        WorkspaceMember.user_id == user.id,
                    )
                )
            ).scalar_one_or_none()
            if member is None:
                await websocket.close(code=4403, reason="Forbidden workspace.")
                return
        execution = await ExecutionRepository(session).get_by_id(workspace_id, execution_id)
        if execution is None:
            await websocket.close(code=4404, reason="Execution not found.")
            return

    await websocket.accept()
    last_seq = after_seq
    terminal_statuses = {"COMPLETED", "FAILED", "CANCELLED", "WAITING_HITL"}
    try:
        for _ in range(120):
            async with websocket.app.state.db.session_scope() as session:
                repo = ExecutionRepository(session)
                ex = await repo.get_by_id(workspace_id, execution_id)
                if ex is None:
                    await websocket.send_text(json.dumps({"event_type": "ws.error", "detail": "Execution removed."}))
                    await websocket.close(code=4404)
                    return
                events = await repo.list_events(workspace_id, execution_id, after_sequence=last_seq, limit=200)
                for ev in events:
                    last_seq = ev.sequence_no
                    await websocket.send_text(
                        json.dumps(
                            {
                                "execution_id": str(execution_id),
                                "sequence_no": ev.sequence_no,
                                "event_type": ev.event_type,
                                "node_key": ev.node_key,
                                "payload": ev.payload,
                                "occurred_at": ev.occurred_at.isoformat(),
                            }
                        )
                    )
                cur_status = ex.status
                cur_score = ex.evaluation_score
                cur_output = ex.output_text

            if cur_status in terminal_statuses:
                await websocket.send_text(
                    json.dumps(
                        {
                            "execution_id": str(execution_id),
                            "event_type": "ws.terminal",
                            "status": cur_status,
                            "evaluation_score": cur_score,
                            "has_output": bool(cur_output),
                        }
                    )
                )
                await websocket.close(code=1000)
                return
            await asyncio.sleep(0.25)
        await websocket.send_text(json.dumps({"execution_id": str(execution_id), "event_type": "ws.timeout"}))
        await websocket.close(code=1000)
    except WebSocketDisconnect:
        return


@router.get("/{execution_id}/logs")
async def get_execution_logs(
    execution_id: uuid.UUID,
    level: str | None = Query(default=None),
    node_key: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    execution = await ExecutionRepository(session).get_by_id(ctx.workspace_id, execution_id)
    if execution is None:
        raise HTTPException(status_code=404, detail="Execution not found.")
    stmt = select(ExecutionLog).where(
        ExecutionLog.workspace_id == ctx.workspace_id,
        ExecutionLog.execution_id == execution_id,
    )
    if level:
        stmt = stmt.where(ExecutionLog.level == level.upper())
    if node_key:
        stmt = stmt.where(ExecutionLog.node_key == node_key)
    total = int((await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one())
    items = (
        await session.execute(stmt.order_by(ExecutionLog.created_at.asc()).limit(limit).offset(offset))
    ).scalars().all()
    return page_response(
        [
            {
                "id": str(log.id),
                "node_key": log.node_key,
                "level": log.level,
                "logger_name": log.logger_name,
                "message": log.message,
                "context": log.context,
                "created_at": log.created_at.isoformat(),
            }
            for log in items
        ],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/{execution_id}/cancel")
async def cancel_execution(
    execution_id: uuid.UUID,
    request: Request,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    repo = ExecutionRepository(session)
    execution = await repo.get_by_id(ctx.workspace_id, execution_id)
    if execution is None:
        raise HTTPException(status_code=404, detail="Execution not found.")
    if execution.user_id != str(ctx.user.id) and ctx.workspace_role not in {"admin", "owner"}:
        raise HTTPException(status_code=403, detail="Only the execution owner or workspace admin can cancel.")
    if execution.status in {"COMPLETED", "FAILED", "CANCELLED"}:
        raise HTTPException(status_code=409, detail=f"Execution cannot be cancelled from status '{execution.status}'.")

    cancel_signal = await request.app.state.ai_client.cancel_execution(
        workspace_id=str(ctx.workspace_id),
        user_id=str(ctx.user.id),
        run_id=str(execution.id),
    )
    await repo.update_state(ctx.workspace_id, execution.id, status="CANCELLED")
    await repo.append_event(
        ctx.workspace_id,
        execution.id,
        event_type="execution.cancelled",
        payload={"cancelled_by": str(ctx.user.id), "engine_notified": bool(cancel_signal.get("ok"))},
    )
    await repo.append_log(
        ctx.workspace_id,
        execution.id,
        level="WARNING",
        message=f"Execution cancelled by user {ctx.user.id}.",
    )
    return ok_response(_serialize_execution(execution))
