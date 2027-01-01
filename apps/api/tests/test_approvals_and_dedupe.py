"""Tests for non-blocking background approval resume and duplicate approval prevention."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from app.config import ApiSettings
from app.execution_sync import apply_engine_result
from app.main import create_app
from app.models import ApprovalRequest, Execution
from app.repositories import ExecutionRepository

API_ROOT = Path(__file__).resolve().parents[1]


def _migrate_sqlite(db_file: Path) -> str:
    url = f"sqlite+aiosqlite:///{db_file.as_posix()}"
    env = dict(os.environ)
    env["DATABASE_URL"] = url
    proc = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=str(API_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    return url


def test_approve_returns_immediately_and_deduplicates_approvals(tmp_path: Path) -> None:
    db_url = _migrate_sqlite(tmp_path / "approvals_fast.db")
    settings = ApiSettings(
        app_env="test",
        log_json=False,
        database_url=db_url,
        cache_use_redis=False,
        jwt_secret="approval-test-jwt-secret-min-32-chars-ok",
        internal_service_secret="approval-test-internal-secret-min-32-chars",
        field_encryption_key="approval-test-field-key-min-32-chars-ok",
        ai_engine_url="http://127.0.0.1:59993",
    )
    app = create_app(settings)

    with TestClient(app) as client:
        reg = client.post(
            "/v1/auth/register",
            json={
                "email": "fast@approvals.test",
                "password": "StrongPassword!123",
                "display_name": "Fast Approver",
            },
        )
        assert reg.status_code == 201
        token = reg.json()["data"]["access_token"]
        ws_id = reg.json()["data"]["default_workspace"]["id"]
        uid = reg.json()["data"]["user"]["id"]
        headers = {"Authorization": f"Bearer {token}"}

        # 1. Verify duplicate PENDING approval prevention & no re-opening after APPROVED
        async def _check_dedupe() -> str:
            async with app.state.db.session_scope() as session:
                exec_repo = ExecutionRepository(session)
                ex = Execution(
                    workspace_id=uuid.UUID(ws_id),
                    user_id=uid,
                    status="RUNNING",
                    input_query="Research AI developments",
                )
                session.add(ex)
                await session.flush()

                payload = {
                    "status": "WAITING_HITL",
                    "thread_id": str(ex.id),
                    "interrupt_payload": {
                        "kind": "web_search_approval",
                        "risk_level": "medium",
                        "summary": "Approval required before web search",
                    },
                    "trace_steps": [],
                }
                first = await apply_engine_result(
                    session, exec_repo, ex, payload, workspace_id=uuid.UUID(ws_id), user_id=uid
                )
                second = await apply_engine_result(
                    session, exec_repo, ex, payload, workspace_id=uuid.UUID(ws_id), user_id=uid
                )
                assert first["approval"] is not None
                assert second["approval"] is not None
                assert first["approval"]["id"] == second["approval"]["id"]

                rows = (
                    await session.execute(
                        select(ApprovalRequest).where(ApprovalRequest.execution_id == ex.id)
                    )
                ).scalars().all()
                assert len(rows) == 1

                # Mark it APPROVED and verify re-syncing the same interrupt does NOT create a new PENDING row
                rows[0].status = "APPROVED"
                await session.flush()
                third = await apply_engine_result(
                    session, exec_repo, ex, payload, workspace_id=uuid.UUID(ws_id), user_id=uid, is_resume=True
                )
                assert third["approval"] is None
                rows_after = (
                    await session.execute(
                        select(ApprovalRequest).where(ApprovalRequest.execution_id == ex.id)
                    )
                ).scalars().all()
                assert len(rows_after) == 1
                assert rows_after[0].status == "APPROVED"

                # Seed a second PENDING approval to test non-blocking HTTP response on slow resume
                ex2 = Execution(
                    workspace_id=uuid.UUID(ws_id),
                    user_id=uid,
                    status="WAITING_HITL",
                    input_query="Slow resume task",
                )
                session.add(ex2)
                await session.flush()
                ap2 = ApprovalRequest(
                    workspace_id=uuid.UUID(ws_id),
                    execution_id=ex2.id,
                    requested_for_user=uid,
                    kind="web_search_approval",
                    risk_level="medium",
                    summary="Slow web approval",
                    preview_payload={"query": "slow"},
                    status="PENDING",
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                )
                session.add(ap2)
                await session.flush()
                return str(ap2.id)

        ap2_id = asyncio.run(_check_dedupe())

        # 2. Simulate a slow (2.5s) AI engine resume; TestClient runs BackgroundTasks after response
        async def _slow_resume(*, workspace_id: str, user_id: str, run_id: str, decision: dict):
            await asyncio.sleep(2.5)
            return {
                "ok": True,
                "data": {
                    "status": "COMPLETED",
                    "final_response": "Resumed cleanly in background.",
                    "trace_steps": [],
                    "artifacts": [],
                },
            }

        orig_resume = app.state.ai_client.resume_execution
        app.state.ai_client.resume_execution = _slow_resume
        try:
            # Verify using direct ASGI invocation? Here TestClient awaits BackgroundTasks before returning,
            # so assert the response payload itself marks background=True & execution.status == RUNNING
            # AND test handler coroutine directly to prove response does not await resume_execution!
            t0 = time.perf_counter()
            from fastapi import BackgroundTasks
            from app.routers.approvals import ApprovalDecisionRequest, approve_execution
            from app.security import AuthUser, WorkspaceContext

            async def _measure_direct():
                async with app.state.db.session_scope() as session:
                    bg = BackgroundTasks()

                    class _FakeReq:
                        pass

                    fake_req = _FakeReq()
                    fake_req.app = app
                    ctx = WorkspaceContext(
                        user=AuthUser(id=uuid.UUID(uid), email="fast@approvals.test", display_name="Fast", role="user"),
                        workspace_id=uuid.UUID(ws_id),
                        workspace_role="owner",
                    )
                    started = time.perf_counter()
                    resp = await approve_execution(
                        approval_id=uuid.UUID(ap2_id),
                        payload=ApprovalDecisionRequest(reason="Looks good"),
                        request=fake_req,  # type: ignore[arg-type]
                        background_tasks=bg,
                        ctx=ctx,
                        session=session,
                    )
                    elapsed_ms = (time.perf_counter() - started) * 1000
                    return resp, elapsed_ms, len(bg.tasks)

            resp, elapsed_ms, task_count = asyncio.run(_measure_direct())
            assert elapsed_ms < 800, f"approve_execution blocked for {elapsed_ms:.1f}ms"
            assert task_count == 1
            assert resp["data"]["status"] == "APPROVED"
            assert resp["data"]["engine_resume"]["background"] is True
            assert resp["data"]["execution"]["status"] == "RUNNING"

            # Verify HTTP route rejects double-approval immediately with 409
            dup = client.post(
                f"/v1/workspaces/{ws_id}/approvals/{ap2_id}/approve",
                headers=headers,
                json={"reason": "Second click"},
            )
            assert dup.status_code == 409
            _ = t0
        finally:
            app.state.ai_client.resume_execution = orig_resume
