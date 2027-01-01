"""HITL approval management routes (list pending, atomic non-blocking approve/reject)."""

from __future__ import annotations

import uuid
from typing import Any

from agentforge_common.logging import get_logger
from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api_responses import ok_response, page_response
from app.execution_sync import apply_engine_result
from app.models import ApprovalRequest
from app.repositories import ApprovalRepository, ConflictError, ExecutionRepository, NotFoundError
from app.security import WorkspaceContext, get_db, require_workspace_role

logger = get_logger("agentforge.api.approvals")

router = APIRouter(prefix="/v1/workspaces/{workspace_id}/approvals", tags=["approvals"])


class ApprovalDecisionRequest(BaseModel):
    reason: str = ""
    edited_payload: dict[str, Any] | None = None


def _serialize_approval(a: ApprovalRequest) -> dict[str, Any]:
    return {
        "id": str(a.id),
        "workspace_id": str(a.workspace_id),
        "execution_id": str(a.execution_id),
        "requested_for_user": a.requested_for_user,
        "kind": a.kind,
        "risk_level": a.risk_level,
        "summary": a.summary,
        "preview_payload": a.preview_payload,
        "status": a.status,
        "decided_by": a.decided_by,
        "decision_reason": a.decision_reason,
        "edited_payload": a.edited_payload,
        "expires_at": a.expires_at.isoformat(),
        "decided_at": a.decided_at.isoformat() if a.decided_at else None,
        "created_at": a.created_at.isoformat(),
    }


async def _resume_execution_background(
    *,
    db_manager,
    ai_client,
    workspace_id: uuid.UUID,
    user_id: str,
    execution_id: uuid.UUID,
    approval_id: uuid.UUID,
    action: str,
    reason: str,
    edited_payload: dict[str, Any] | None = None,
) -> None:
    """Resume (or close on reject) the AI Engine checkpoint outside the HTTP response path."""
    decision: dict[str, Any] = {
        "approval_id": str(approval_id),
        "action": action,
        "reason": reason,
    }
    if edited_payload is not None:
        decision["edited_payload"] = edited_payload

    try:
        resume = await ai_client.resume_execution(
            workspace_id=str(workspace_id),
            user_id=user_id,
            run_id=str(execution_id),
            decision=decision,
        )
    except Exception as exc:
        logger.warning("Background resume failed for execution %s: %s", execution_id, type(exc).__name__)
        resume = {"ok": False, "detail": type(exc).__name__}

    if action == "reject":
        if not resume.get("ok"):
            logger.debug("Reject notification for execution %s not delivered: %s", execution_id, resume.get("detail"))
        return

    try:
        async with db_manager.session_scope() as bg_session:
            exec_repo = ExecutionRepository(bg_session)
            ex = await exec_repo.get_by_id(workspace_id, execution_id)
            if ex is None:
                return
            if resume.get("ok"):
                await apply_engine_result(
                    bg_session,
                    exec_repo,
                    ex,
                    resume.get("data") or {},
                    workspace_id=workspace_id,
                    user_id=user_id,
                    is_resume=True,
                )
            else:
                detail = str(resume.get("detail") or "AI engine resume failed.")
                await exec_repo.update_state(
                    workspace_id,
                    execution_id,
                    status="FAILED",
                    error_code="RESUME_FAILED",
                    error_message=detail,
                )
                await exec_repo.append_event(
                    workspace_id,
                    execution_id,
                    event_type="execution.failed",
                    payload={"error_code": "RESUME_FAILED", "detail": detail},
                )
                await exec_repo.append_log(
                    workspace_id,
                    execution_id,
                    level="ERROR",
                    message=f"Background resume failed for approval {approval_id}: {detail}",
                )
    except Exception:
        logger.exception("Failed persisting background resume result for execution %s", execution_id)


@router.get("")
async def list_approvals(
    status_filter: str = Query(default="PENDING", alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    stmt = select(ApprovalRequest).where(ApprovalRequest.workspace_id == ctx.workspace_id)
    if status_filter.upper() != "ALL":
        stmt = stmt.where(ApprovalRequest.status == status_filter.upper())
    if ctx.workspace_role not in {"admin", "owner"}:
        stmt = stmt.where(ApprovalRequest.requested_for_user == str(ctx.user.id))

    total = int((await session.execute(select(func.count()).select_from(stmt.subquery()))).scalar_one())
    items = (
        await session.execute(stmt.order_by(ApprovalRequest.created_at.desc()).limit(limit).offset(offset))
    ).scalars().all()
    return page_response([_serialize_approval(a) for a in items], total=total, limit=limit, offset=offset)


@router.post("/{approval_id}/approve")
async def approve_execution(
    approval_id: uuid.UUID,
    payload: ApprovalDecisionRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    repo = ApprovalRepository(session)
    existing = await repo.get_by_id(ctx.workspace_id, approval_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Approval request not found.")
    if existing.requested_for_user != str(ctx.user.id) and ctx.workspace_role not in {"admin", "owner"}:
        raise HTTPException(status_code=403, detail="Not authorized to decide this approval request.")

    try:
        decided = await repo.decide_once(
            ctx.workspace_id,
            approval_id,
            action="approve",
            decided_by=str(ctx.user.id),
            reason=payload.reason,
            edited_payload=payload.edited_payload,
        )
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    exec_repo = ExecutionRepository(session)
    await exec_repo.update_state(ctx.workspace_id, decided.execution_id, status="RUNNING")
    await exec_repo.append_event(
        ctx.workspace_id,
        decided.execution_id,
        event_type="approval.approved",
        payload={"approval_id": str(decided.id), "decided_by": str(ctx.user.id), "reason": payload.reason},
    )
    await exec_repo.append_log(
        ctx.workspace_id,
        decided.execution_id,
        level="INFO",
        message=f"Approval {decided.id} approved by {ctx.user.id}; resuming in background.",
    )
    # Commit BEFORE returning & spawning background task so DB readers see APPROVED immediately.
    await session.commit()

    background_tasks.add_task(
        _resume_execution_background,
        db_manager=request.app.state.db,
        ai_client=request.app.state.ai_client,
        workspace_id=ctx.workspace_id,
        user_id=str(ctx.user.id),
        execution_id=decided.execution_id,
        approval_id=decided.id,
        action="approve",
        reason=payload.reason,
        edited_payload=payload.edited_payload,
    )

    data = _serialize_approval(decided)
    data["engine_resume"] = {"dispatched": True, "background": True, "detail": None}
    data["execution"] = {"id": str(decided.execution_id), "status": "RUNNING"}
    return ok_response(data)


@router.post("/{approval_id}/reject")
async def reject_execution(
    approval_id: uuid.UUID,
    payload: ApprovalDecisionRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    ctx: WorkspaceContext = Depends(require_workspace_role("viewer")),
    session: AsyncSession = Depends(get_db),
):
    repo = ApprovalRepository(session)
    existing = await repo.get_by_id(ctx.workspace_id, approval_id)
    if existing is None:
        raise HTTPException(status_code=404, detail="Approval request not found.")
    if existing.requested_for_user != str(ctx.user.id) and ctx.workspace_role not in {"admin", "owner"}:
        raise HTTPException(status_code=403, detail="Not authorized to decide this approval request.")

    try:
        decided = await repo.decide_once(
            ctx.workspace_id,
            approval_id,
            action="reject",
            decided_by=str(ctx.user.id),
            reason=payload.reason,
        )
    except ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    exec_repo = ExecutionRepository(session)
    await exec_repo.update_state(ctx.workspace_id, decided.execution_id, status="CANCELLED")
    await exec_repo.append_event(
        ctx.workspace_id,
        decided.execution_id,
        event_type="approval.rejected",
        payload={"approval_id": str(decided.id), "decided_by": str(ctx.user.id), "reason": payload.reason},
    )
    await exec_repo.append_log(
        ctx.workspace_id,
        decided.execution_id,
        level="WARNING",
        message=f"Approval {decided.id} rejected by {ctx.user.id}; execution cancelled.",
    )
    await session.commit()

    background_tasks.add_task(
        _resume_execution_background,
        db_manager=request.app.state.db,
        ai_client=request.app.state.ai_client,
        workspace_id=ctx.workspace_id,
        user_id=str(ctx.user.id),
        execution_id=decided.execution_id,
        approval_id=decided.id,
        action="reject",
        reason=payload.reason,
    )

    data = _serialize_approval(decided)
    data["engine_resume"] = {"dispatched": True, "background": True, "detail": None}
    data["execution"] = {"id": str(decided.execution_id), "status": "CANCELLED"}
    return ok_response(data)
