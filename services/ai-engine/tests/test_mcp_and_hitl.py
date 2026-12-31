"""Tests for MCP tool integration, permissions, timeouts, built-in tools, and checkpoint-native HITL."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from agentforge_common.internal_auth import mint_internal_token
from fastapi.testclient import TestClient

from app.config import EngineSettings
from app.engine.checkpointer import open_checkpointer
from app.engine.config_loader import AgentConfigSpec
from app.engine.executor import BaseAgent
from app.engine.graph import ExecutionEngine
from app.engine.registry import build_default_registry
from app.engine.state import AgentArtifact, TaskSpec
from app.engine.supervisor import SupervisorAgent
from app.main import create_app
from app.mcp import (
    ApprovalConflictError,
    ApprovalExpiredError,
    ApprovalStore,
    MCPClientManager,
    MCPServerConfig,
    ToolDefinition,
    ToolRegistry,
    register_builtin_tools,
)
from app.retrieval import HybridRAGStore, LocalHashEmbedder

_SECRET = "test-internal-secret-value-at-least-32-chars"


def _mock_mcp_rpc(request: httpx.Request) -> httpx.Response:
    body = json.loads(request.content.decode("utf-8"))
    method = body.get("method")
    rpc_id = body.get("id")
    if method == "tools/list":
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "tools": [
                        {
                            "name": "create_ticket",
                            "description": "Create an external issue ticket",
                            "inputSchema": {"type": "object", "properties": {"title": {"type": "string"}}},
                        }
                    ]
                },
            },
        )
    if method == "tools/call":
        params = body.get("params") or {}
        args = params.get("arguments") or {}
        return httpx.Response(
            200,
            json={
                "jsonrpc": "2.0",
                "id": rpc_id,
                "result": {
                    "content": [
                        {
                            "type": "text",
                            "text": json.dumps({"ticket_id": "TCK-42", "title": args.get("title")}),
                        }
                    ]
                },
            },
        )
    return httpx.Response(404)


@pytest.mark.asyncio
async def test_builtin_tools_permissions_sandbox_and_timeout(tmp_path: Path) -> None:
    rag = HybridRAGStore(
        persist_dir=tmp_path / "rag",
        embedder=LocalHashEmbedder(dimension=128),
        prefer_chromadb=False,
    )
    rag.ingest_file(
        document_id="d1",
        workspace_id="ws-1",
        owner_user_id="alice",
        file_name="notes.md",
        content=b"AgentForge supports checkpoint-native HITL approval.",
        visibility="workspace",
    )

    async def _search(q: str, limit: int):
        return [{"title": "Example", "url": "https://example.org", "snippet": f"Hit for {q}"}]

    tools = register_builtin_tools(
        ToolRegistry(),
        rag_store=rag,
        file_sandbox_root=tmp_path / "sandbox",
        web_search_fn=_search,
    )

    # 1. Calculator (no approval needed)
    calc = await tools.execute("calculator", {"expression": "12 * 8"})
    assert calc.ok is True and calc.output["result"] == 96

    # 2. Document search (isolated by workspace/user)
    ds = await tools.execute("document_search", {"query": "HITL approval"}, context={"workspace_id": "ws-1", "user_id": "alice"})
    assert ds.ok is True and len(ds.output["citations"]) == 1

    # 3. Permission enforcement blocks unauthorized tool
    denied = await tools.execute("calculator", {"expression": "1+1"}, allowed_tools=["document_search"])
    assert denied.ok is False and denied.error_code == "PERMISSION_DENIED"

    # 4. Restricted tools block BEFORE execution if not approved
    blocked_web = await tools.execute("web_search", {"query": "AI"}, approved=False)
    assert blocked_web.ok is False and blocked_web.error_code == "APPROVAL_REQUIRED"

    ok_web = await tools.execute("web_search", {"query": "AI"}, approved=True)
    assert ok_web.ok is True and ok_web.output["results"][0]["title"] == "Example"

    # 5. Sandboxed file_ops blocks path traversal even when approved!
    traversal = await tools.execute("file_ops", {"operation": "read", "path": "../outside.txt"}, approved=True)
    assert traversal.ok is False and "escapes approved sandbox" in (traversal.error or "")

    write_ok = await tools.execute("file_ops", {"operation": "write", "path": "report.txt", "content": "verified"}, approved=True)
    assert write_ok.ok is True and write_ok.output["bytes_written"] == 8

    # 6. Timeout handling
    async def _slow(args, ctx):
        await asyncio.sleep(1.0)
        return "never"

    tools.register(
        ToolDefinition(name="slow_tool", timeout_seconds=0.05, risk_level="low", requires_approval=False),
        _slow,
    )
    timed_out = await tools.execute("slow_tool", {})
    assert timed_out.ok is False and timed_out.error_code == "TOOL_TIMEOUT"


@pytest.mark.asyncio
async def test_mcp_discovery_registration_and_approval_gated_execution() -> None:
    tools = ToolRegistry()
    mcp = MCPClientManager(tools, transports={"tracker": httpx.MockTransport(_mock_mcp_rpc)})
    mcp.register_server(
        MCPServerConfig(
            server_id="tracker",
            name="Issue Tracker MCP",
            transport="streamable_http",
            endpoint_or_command="https://mcp.example.local/rpc",
            default_risk_level="high",
            require_approval_by_default=True,
        )
    )
    discovered = await mcp.discover_and_register("tracker")
    assert len(discovered) == 1
    assert discovered[0].name == "mcp:tracker:create_ticket"

    # Cannot execute before approval
    blocked = await tools.execute("mcp:tracker:create_ticket", {"title": "Fix bug"}, approved=False)
    assert blocked.ok is False and blocked.error_code == "APPROVAL_REQUIRED"

    # Executes after approval
    executed = await tools.execute("mcp:tracker:create_ticket", {"title": "Fix bug"}, approved=True)
    assert executed.ok is True and executed.output["ticket_id"] == "TCK-42"


@pytest.mark.asyncio
async def test_hitl_approval_rejection_timeout_and_checkpoint_resumption_no_restart(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    tools = register_builtin_tools(ToolRegistry(), file_sandbox_root=sandbox)
    approvals = ApprovalStore(tmp_path / "approvals.json")
    ckpt_file = tmp_path / "hitl_tool.db"

    upstream_counter = {"runs": 0}

    class _CountingUpstream(BaseAgent):
        spec = AgentConfigSpec(agent_id="prep_agent", name="Prep", capabilities=["prep"])

        async def run(self, task: TaskSpec, shared_context: dict[str, Any]) -> AgentArtifact:
            upstream_counter["runs"] += 1
            return AgentArtifact(task_id=task.task_id, agent_id="prep_agent", summary="Prepared report content")

    registry = build_default_registry()
    registry.register(_CountingUpstream())

    async def _plan_write(state, specs):
        return [
            TaskSpec(task_id="prep_1", agent_id="prep_agent", goal="Prepare report"),
            TaskSpec(
                task_id="tool_1",
                agent_id="tool_executor",
                goal="Write approved report",
                depends_on=["prep_1"],
                payload={
                    "tool_name": "file_ops",
                    "arguments": {"operation": "write", "path": "out/summary.txt", "content": "APPROVED_DATA"},
                },
            ),
        ]

    async with open_checkpointer(sqlite_path=str(ckpt_file)) as (saver, _):
        engine = ExecutionEngine(
            registry=registry,
            supervisor=SupervisorAgent(registry, llm_planner=_plan_write),
            checkpointer=saver,
            tool_registry=tools,
            approval_store=approvals,
        )

        # --- Case 1: APPROVE & RESUME (never restarts upstream wave!) ---
        paused = await engine.invoke(run_id="run-apr-1", query="Save report", workspace_id="ws-1", user_id="alice")
        assert paused["status"] == "WAITING_HITL"
        assert upstream_counter["runs"] == 1
        assert not (sandbox / "out/summary.txt").exists()  # NEVER executed before approval!

        apr_id = paused["interrupt_payload"]["approval_id"]
        assert approvals.get(apr_id).status == "PENDING"
        # Event bus notified frontend
        assert any(e.event_type == "hitl.required" for e in engine.event_bus.get_history("run-apr-1"))

        rec = approvals.decide(apr_id, action="approve", decided_by="alice", reason="Verified content")
        assert rec.status == "APPROVED"
        with pytest.raises(ApprovalConflictError):
            approvals.decide(apr_id, action="reject", decided_by="alice")

        resumed = await engine.resume(run_id="run-apr-1", decision={"action": "approve", "reason": "Verified content"})
        assert resumed["status"] == "COMPLETED"
        assert upstream_counter["runs"] == 1  # PROVES workflow resumed checkpoint instead of restarting!
        assert (sandbox / "out/summary.txt").read_text(encoding="utf-8") == "APPROVED_DATA"

        # --- Case 2: REJECT (file never created!) ---
        sandbox_file_2 = sandbox / "out/summary.txt"
        sandbox_file_2.unlink()
        paused_rej = await engine.invoke(run_id="run-rej-1", query="Save report", workspace_id="ws-1", user_id="alice")
        assert paused_rej["status"] == "WAITING_HITL"
        rej_id = paused_rej["interrupt_payload"]["approval_id"]
        approvals.decide(rej_id, action="reject", decided_by="alice", reason="Not permitted")
        resumed_rej = await engine.resume(run_id="run-rej-1", decision={"action": "reject", "reason": "Not permitted"})
        assert resumed_rej["status"] == "COMPLETED"
        assert not sandbox_file_2.exists()
        assert "blocked (rejected)" in resumed_rej["final_response"].lower()

    # --- Case 3: APPROVAL TIMEOUT EXPIRATION ---
    exp_rec = approvals.create(
        run_id="run-exp-1",
        workspace_id="ws-1",
        requested_for_user="alice",
        tool_name="file_ops",
        risk_level="high",
        summary="Expired test",
        arguments_preview={"operation": "write"},
        ttl_seconds=0.05,
    )
    time.sleep(0.1)
    with pytest.raises(ApprovalExpiredError):
        approvals.decide(exp_rec.approval_id, action="approve", decided_by="alice")


def test_fastapi_mcp_and_approval_endpoints(tmp_path: Path) -> None:
    rag = HybridRAGStore(
        persist_dir=tmp_path / "rag",
        embedder=LocalHashEmbedder(dimension=128),
        prefer_chromadb=False,
    )
    tools = register_builtin_tools(ToolRegistry(), rag_store=rag, file_sandbox_root=tmp_path / "sandbox")
    mcp = MCPClientManager(tools, transports={"tracker": httpx.MockTransport(_mock_mcp_rpc)})
    approvals = ApprovalStore(tmp_path / "approvals.json")
    settings = EngineSettings(
        app_env="test",
        log_json=False,
        internal_service_secret=_SECRET,
        database_url="",
        ollama_base_url="",
        checkpoint_sqlite_path=str(tmp_path / "api_ckpt.db"),
        cache_use_redis=False,
    )
    app = create_app(settings, rag_store=rag, tool_registry=tools, mcp_manager=mcp, approval_store=approvals)
    token = mint_internal_token(_SECRET, scopes=("tools:execute", "mcp:manage", "approvals:decide"))
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        listed = client.get("/internal/v1/tools", headers=headers)
        assert listed.status_code == 200
        names = {t["name"] for t in listed.json()["tools"]}
        assert {"calculator", "web_search", "document_search", "file_ops"}.issubset(names)

        # Register MCP server and discover remote tool
        srv = client.post(
            "/internal/v1/mcp/servers",
            headers=headers,
            json={
                "server_id": "tracker",
                "name": "Tracker MCP",
                "transport": "streamable_http",
                "endpoint_or_command": "https://mcp.example.local/rpc",
            },
        )
        assert srv.status_code == 200
        disc = client.post("/internal/v1/mcp/servers/tracker/discover", headers=headers)
        assert disc.status_code == 200 and len(disc.json()["tools"]) == 1

        # Restricted execution blocked with 409; unauthorized with 403
        blocked = client.post(
            "/internal/v1/tools/mcp:tracker:create_ticket/execute",
            headers=headers,
            json={"arguments": {"title": "Alert"}, "approved": False},
        )
        assert blocked.status_code == 409

        denied = client.post(
            "/internal/v1/tools/calculator/execute",
            headers=headers,
            json={"arguments": {"expression": "1+1"}, "allowed_tools": ["document_search"]},
        )
        assert denied.status_code == 403

        ok = client.post(
            "/internal/v1/tools/mcp:tracker:create_ticket/execute",
            headers=headers,
            json={"arguments": {"title": "Alert"}, "approved": True},
        )
        assert ok.status_code == 200 and ok.json()["output"]["ticket_id"] == "TCK-42"

        # List approvals endpoint works cleanly
        aprs = client.get("/internal/v1/approvals", headers=headers)
        assert aprs.status_code == 200 and aprs.json()["approvals"] == []
