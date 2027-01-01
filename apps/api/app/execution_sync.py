"""Shared helper syncing AI Execution Engine responses into Control Plane PostgreSQL/SQLite tables."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ApprovalRequest, Execution, Message
from app.repositories import ExecutionRepository

_VALID_STATUSES = {"QUEUED", "RUNNING", "WAITING_HITL", "VERIFYING", "COMPLETED", "CANCELLED", "FAILED"}
_VALID_APPROVAL_KINDS = {"web_search_approval", "mcp_tool_approval", "evidence_conflict", "workflow_gate"}
_VALID_RISK_LEVELS = {"low", "medium", "high", "critical"}


def collect_citations(artifacts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    citations: list[dict[str, Any]] = []
    for art in artifacts:
        if not isinstance(art, dict):
            continue
        for c in art.get("citations") or []:
            if not isinstance(c, dict):
                continue
            src = str(c.get("source") or c.get("file_name") or c.get("url") or "").strip()
            title = str(c.get("title") or c.get("file_name") or src).strip()
            if not src and not title:
                continue
            key = (src, title)
            if key in seen:
                continue
            seen.add(key)
            citations.append({**c, "source": src or title, "title": title or src})
    return citations


async def apply_engine_result(
    session: AsyncSession,
    exec_repo: ExecutionRepository,
    execution: Execution,
    engine_data: dict[str, Any],
    *,
    workspace_id: uuid.UUID,
    user_id: str,
    is_resume: bool = False,
) -> dict[str, Any]:
    """Persist AI engine status, trace events, logs, artifacts, eval score, citations, and HITL approvals."""
    raw_status = str(engine_data.get("status") or "COMPLETED").upper()
    new_status = raw_status if raw_status in _VALID_STATUSES else "COMPLETED"
    final_response = str(engine_data.get("final_response") or "").strip()
    artifacts = list(engine_data.get("artifacts") or [])
    trace_steps = list(engine_data.get("trace_steps") or [])
    errors = list(engine_data.get("errors") or [])
    verification = engine_data.get("verification_report") or {}
    interrupt_payload = engine_data.get("interrupt_payload")
    citations = collect_citations(artifacts)

    snapshot = dict(execution.state_snapshot or {})
    if engine_data.get("execution_mode"):
        snapshot["execution_mode"] = engine_data.get("execution_mode")
    if engine_data.get("checkpointer"):
        snapshot["checkpointer"] = engine_data.get("checkpointer")
    snapshot["artifacts"] = artifacts
    snapshot["citations"] = citations
    snapshot["verification_report"] = verification
    snapshot["errors"] = errors
    if interrupt_payload is not None and new_status == "WAITING_HITL":
        snapshot["interrupt_payload"] = interrupt_payload
    elif new_status in {"COMPLETED", "CANCELLED", "FAILED"}:
        snapshot.pop("interrupt_payload", None)

    score_val: int | None = None
    if isinstance(verification, dict) and verification.get("score") is not None:
        try:
            score_val = max(0, min(100, int(round(float(verification["score"])))))
        except (TypeError, ValueError):
            score_val = None

    err_code = None
    err_msg = None
    if new_status == "FAILED" and errors:
        first_err = errors[0] if isinstance(errors[0], dict) else {"message": str(errors[0])}
        err_code = str(first_err.get("error_code") or "EXECUTION_ERROR")[:64]
        err_msg = str(first_err.get("message") or first_err)[:1000]

    existing_steps_count = int(snapshot.get("_persisted_trace_count") or 0) if is_resume else 0
    steps_to_write = trace_steps[existing_steps_count:] if len(trace_steps) >= existing_steps_count else trace_steps
    snapshot["_persisted_trace_count"] = len(trace_steps)

    execution = await exec_repo.update_state(
        workspace_id,
        execution.id,
        status=new_status,
        state_snapshot=snapshot,
        checkpoint_ref=str(engine_data.get("thread_id") or execution.checkpoint_ref or execution.id),
        output_text=final_response or execution.output_text,
        error_code=err_code,
        error_message=err_msg,
    )
    if engine_data.get("intent"):
        execution.route = str(engine_data["intent"])[:64]
    if score_val is not None:
        execution.evaluation_score = score_val
    if isinstance(verification, dict) and verification.get("passed") is not None:
        execution.grounding_action = "pass" if bool(verification["passed"]) else "abstain"
        execution.grounding_report = verification

    # Persist every trace step as a durable ExecutionEvent + ExecutionLog
    # On resume, only append new trace steps beyond what was already recorded to keep timeline clean.
    for step in steps_to_write:
        if not isinstance(step, dict):
            continue
        node_key = str(step.get("agent_id") or step.get("node") or "")[:80] or None
        step_status = str(step.get("status") or "completed")
        await exec_repo.append_event(
            workspace_id,
            execution.id,
            event_type=f"node.{step_status}",
            node_key=node_key,
            payload={
                "node": step.get("node"),
                "agent_id": step.get("agent_id"),
                "task_id": step.get("task_id"),
                "latency_ms": step.get("latency_ms"),
                "attempts": step.get("attempts"),
                "detail": step.get("detail"),
            },
        )
        level = "ERROR" if step_status == "failed" else ("WARNING" if step_status in {"skipped", "recovered"} else "INFO")
        await exec_repo.append_log(
            workspace_id,
            execution.id,
            level=level,
            node_key=node_key,
            logger_name="agentforge.ai_engine",
            message=f"[{step_status}] {step.get('agent_id') or step.get('node')}: {step.get('detail') or ''}".strip(),
            context={"latency_ms": step.get("latency_ms"), "attempts": step.get("attempts")},
        )

    created_approval: dict[str, Any] | None = None
    if new_status == "WAITING_HITL":
        int_dict = interrupt_payload if isinstance(interrupt_payload, dict) else {"summary": str(interrupt_payload or "Approval required")}
        raw_kind = str(int_dict.get("kind") or "workflow_gate")
        kind = raw_kind if raw_kind in _VALID_APPROVAL_KINDS else "workflow_gate"
        raw_risk = str(int_dict.get("risk_level") or "medium").lower()
        risk = raw_risk if raw_risk in _VALID_RISK_LEVELS else "medium"
        summary = str(int_dict.get("summary") or f"Approval required for execution {execution.id}")

        # Prevent duplicate PENDING cards or re-opening an already APPROVED/REJECTED gate for this step.
        existing_ap = (
            await session.execute(
                select(ApprovalRequest)
                .where(
                    ApprovalRequest.workspace_id == workspace_id,
                    ApprovalRequest.execution_id == execution.id,
                    ApprovalRequest.kind == kind,
                    ApprovalRequest.summary == summary,
                    ApprovalRequest.status.in_(("PENDING", "APPROVED", "REJECTED")),
                )
                .order_by(ApprovalRequest.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        if existing_ap is not None:
            if existing_ap.status == "PENDING":
                created_approval = {
                    "id": str(existing_ap.id),
                    "kind": existing_ap.kind,
                    "risk_level": existing_ap.risk_level,
                    "summary": existing_ap.summary,
                    "status": existing_ap.status,
                    "expires_at": existing_ap.expires_at.isoformat(),
                }
        else:
            ap = ApprovalRequest(
                workspace_id=workspace_id,
                execution_id=execution.id,
                requested_for_user=user_id,
                kind=kind,
                risk_level=risk,
                summary=summary,
                preview_payload=int_dict,
                status="PENDING",
                expires_at=datetime.now(UTC) + timedelta(hours=1),
            )
            session.add(ap)
            await session.flush()
            created_approval = {
                "id": str(ap.id),
                "kind": ap.kind,
                "risk_level": ap.risk_level,
                "summary": ap.summary,
                "status": ap.status,
                "expires_at": ap.expires_at.isoformat(),
            }
            await exec_repo.append_event(
                workspace_id,
                execution.id,
                event_type="execution.waiting_hitl",
                node_key="human_approval_agent",
                payload={"approval_id": str(ap.id), "kind": ap.kind, "risk_level": ap.risk_level, "summary": ap.summary},
            )
            await exec_repo.append_log(
                workspace_id,
                execution.id,
                level="WARNING",
                node_key="human_approval_agent",
                message=f"Execution paused waiting for human approval ({ap.id}): {ap.summary}",
            )
    elif new_status == "COMPLETED":
        await exec_repo.append_event(
            workspace_id,
            execution.id,
            event_type="execution.completed",
            payload={"score": score_val, "citations_count": len(citations), "execution_mode": engine_data.get("execution_mode")},
        )
        await exec_repo.append_log(
            workspace_id,
            execution.id,
            level="INFO",
            message=f"Execution completed (score={score_val}, citations={len(citations)}).",
        )
    elif new_status == "FAILED":
        await exec_repo.append_event(
            workspace_id,
            execution.id,
            event_type="execution.failed",
            payload={"error_code": err_code, "error_message": err_msg},
        )
        await exec_repo.append_log(
            workspace_id,
            execution.id,
            level="ERROR",
            message=f"Execution failed: {err_code} - {err_msg}",
        )

    if final_response and execution.conversation_id is not None and new_status in {"COMPLETED", "FAILED", "CANCELLED"}:
        session.add(
            Message(
                workspace_id=workspace_id,
                conversation_id=execution.conversation_id,
                execution_id=execution.id,
                role="assistant",
                content=final_response,
                citations=citations,
                metadata_json={
                    "intent": engine_data.get("intent"),
                    "execution_mode": engine_data.get("execution_mode"),
                    "evaluation_score": score_val,
                },
            )
        )
    await session.flush()
    return {"citations": citations, "approval": created_approval}
