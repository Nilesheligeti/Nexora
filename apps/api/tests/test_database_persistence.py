"""Integration tests for all 17 persistent AgentForge entities, Alembic migrations,
workspace isolation, soft deletion, pagination, transactions, and restart durability.
"""

from __future__ import annotations

import hashlib
import subprocess
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import ApiSettings
from app.db import DatabaseManager
from app.models import Agent, AgentVersion, ExecutionLog, Message
from app.repositories import (
    AgentRepository,
    ApprovalRepository,
    ConflictError,
    ConversationRepository,
    ExecutionRepository,
    KnowledgeDocumentRepository,
    LLMRepository,
    ToolRepository,
    WorkflowRepository,
    WorkspaceRepository,
)
from app.schemas import (
    AgentConfigInput,
    AgentCreate,
    ApprovalRequestCreate,
    ConversationCreate,
    ExecutionCreate,
    KnowledgeDocumentCreate,
    LLMConfigurationCreate,
    LLMProviderCreate,
    MessageCreate,
    PageParams,
    ToolCreate,
    WorkflowCreate,
    WorkflowEdgeCreate,
    WorkflowNodeCreate,
    WorkspaceCreate,
)

API_ROOT = Path(__file__).resolve().parents[1]


def _run_alembic(db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    cmd = [
        sys.executable,
        "-m",
        "alembic",
        "-x",
        "unused=1",
        *args,
    ]
    import os

    env = dict(os.environ)
    env["DATABASE_URL"] = db_url
    return subprocess.run(
        cmd,
        cwd=str(API_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _sqlite_url(db_file: Path) -> str:
    return f"sqlite+aiosqlite:///{db_file.as_posix()}"


def _db_manager(db_file: Path) -> DatabaseManager:
    settings = ApiSettings(
        app_env="test",
        database_url=_sqlite_url(db_file),
        cache_use_redis=False,
        internal_service_secret="test-internal-secret-value-at-least-32-chars",
    )
    return DatabaseManager(settings)


def test_alembic_postgres_offline_ddl_generates_all_17_tables() -> None:
    proc = _run_alembic("postgresql+psycopg://user:pass@localhost:5432/agentforge", "upgrade", "head", "--sql")
    assert proc.returncode == 0, proc.stderr
    sql = proc.stdout
    assert "CREATE SCHEMA IF NOT EXISTS app" in sql
    expected_tables = [
        "workspaces",
        "llm_providers",
        "llm_configurations",
        "tools",
        "agents",
        "agent_configurations",
        "agent_versions",
        "workflows",
        "workflow_nodes",
        "workflow_edges",
        "conversations",
        "executions",
        "messages",
        "execution_events",
        "execution_logs",
        "approval_requests",
        "knowledge_documents",
    ]
    for table in expected_tables:
        assert f"CREATE TABLE app.{table}" in sql, f"Missing CREATE TABLE app.{table}"
    assert "JSONB" in sql
    assert "fk_agents_active_version_id" in sql


def test_alembic_upgrade_downgrade_reupgrade_cycle(tmp_path: Path) -> None:
    db_file = tmp_path / "migration_cycle.db"
    url = _sqlite_url(db_file)
    up1 = _run_alembic(url, "upgrade", "head")
    assert up1.returncode == 0, up1.stderr
    down = _run_alembic(url, "downgrade", "base")
    assert down.returncode == 0, down.stderr
    up2 = _run_alembic(url, "upgrade", "head")
    assert up2.returncode == 0, up2.stderr


@pytest.mark.asyncio
async def test_all_17_entities_isolation_pagination_soft_delete_and_restart(tmp_path: Path) -> None:
    db_file = tmp_path / "agentforge_integration.db"
    up = _run_alembic(_sqlite_url(db_file), "upgrade", "head")
    assert up.returncode == 0, up.stderr

    db = _db_manager(db_file)
    try:
        async with db.session_scope() as session:
            ws_repo = WorkspaceRepository(session)
            llm_repo = LLMRepository(session)
            tool_repo = ToolRepository(session)
            agent_repo = AgentRepository(session)
            wf_repo = WorkflowRepository(session)
            conv_repo = ConversationRepository(session)
            exec_repo = ExecutionRepository(session)
            approval_repo = ApprovalRepository(session)
            doc_repo = KnowledgeDocumentRepository(session)

            # 1. Workspaces (two isolated tenants)
            ws_a = await ws_repo.create(WorkspaceCreate(slug="alpha-team", name="Alpha Team"))
            ws_b = await ws_repo.create(WorkspaceCreate(slug="beta-team", name="Beta Team"))

            # 2-3. LLM Provider & Configuration
            provider = await llm_repo.create_provider(
                ws_a.id,
                LLMProviderCreate(provider_type="openai", display_name="OpenAI Prod"),
            )
            llm_cfg = await llm_repo.create_configuration(
                ws_a.id,
                LLMConfigurationCreate(
                    provider_id=provider.id,
                    alias="balanced",
                    model_name="gpt-4o-mini",
                    encrypted_api_key=b"encrypted-bytes-placeholder",
                    key_version="v1",
                    is_default=True,
                ),
            )

            # 4. Tools
            tool_rag = await tool_repo.create(
                ws_a.id,
                ToolCreate(slug="doc-search", name="Doc Search", tool_type="builtin", risk_level="low"),
            )

            # 5-7. Agent, Configuration & immutable Versions
            agent, cfg, v1 = await agent_repo.create_with_initial_version(
                ws_a.id,
                AgentCreate(
                    slug="research-lead",
                    name="Research Lead",
                    agent_type="supervisor",
                    created_by="alice",
                    configuration=AgentConfigInput(
                        llm_configuration_id=llm_cfg.id,
                        system_prompt="Coordinate specialist agents.",
                        temperature=0.1,
                        max_steps=8,
                        tool_ids=[str(tool_rag.id)],
                    ),
                ),
            )
            v2 = await agent_repo.publish_version(
                ws_a.id,
                agent.id,
                AgentConfigInput(
                    llm_configuration_id=llm_cfg.id,
                    system_prompt="Coordinate specialist agents and verify citations.",
                    temperature=0.0,
                    max_steps=10,
                    tool_ids=[str(tool_rag.id)],
                ),
                change_note="Enabled stricter citation policy",
                created_by="alice",
            )
            assert v1.version_number == 1
            assert v2.version_number == 2
            assert v1.checksum != v2.checksum
            assert agent.active_version_id == v2.id
            assert cfg.max_steps == 10

            # 8-10. Workflow, Nodes & Edges
            workflow = await wf_repo.create(
                ws_a.id,
                WorkflowCreate(slug="research-flow", name="Research Flow", status="active", created_by="alice"),
            )
            n_start = await wf_repo.add_node(
                ws_a.id,
                workflow.id,
                WorkflowNodeCreate(node_key="start", node_type="start", label="Start"),
            )
            n_sup = await wf_repo.add_node(
                ws_a.id,
                workflow.id,
                WorkflowNodeCreate(
                    node_key="supervisor", node_type="supervisor", label="Supervisor", agent_id=agent.id
                ),
            )
            await wf_repo.add_edge(
                ws_a.id,
                workflow.id,
                WorkflowEdgeCreate(
                    edge_key="e_start_sup", source_node_id=n_start.id, target_node_id=n_sup.id, label="begin"
                ),
            )

            # 11-12. Conversation & Message
            conv = await conv_repo.create(
                ws_a.id,
                ConversationCreate(user_id="alice", title="Policy Audit", pinned_agent_id=agent.id),
            )
            msg = await conv_repo.add_message(
                ws_a.id,
                MessageCreate(conversation_id=conv.id, role="user", content="Check Q4 policy compliance."),
            )

            # 13-15. Execution, Events (monotonic) & Logs
            execution = await exec_repo.create(
                ws_a.id,
                ExecutionCreate(
                    user_id="alice",
                    input_query="Check Q4 policy compliance.",
                    workflow_id=workflow.id,
                    agent_id=agent.id,
                    agent_version_id=v2.id,
                    conversation_id=conv.id,
                    correlation_id="cid-restart-01",
                ),
            )
            await exec_repo.update_state(
                ws_a.id,
                execution.id,
                status="WAITING_HITL",
                checkpoint_ref="lg:thread:policy-01:cp-004",
                state_snapshot={"step": 4, "pending_tool": "web_search", "query": "EU AI Act 2026"},
            )
            ev1 = await exec_repo.append_event(ws_a.id, execution.id, event_type="node.started", node_key="supervisor")
            ev2 = await exec_repo.append_event(ws_a.id, execution.id, event_type="hitl.required", node_key="hitl_gate")
            assert (ev1.sequence_no, ev2.sequence_no) == (1, 2)
            await exec_repo.append_log(
                ws_a.id, execution.id, level="INFO", node_key="hitl_gate", message="Paused for web approval."
            )

            # 16. Approval Request (HITL)
            approval = await approval_repo.create(
                ws_a.id,
                ApprovalRequestCreate(
                    execution_id=execution.id,
                    requested_for_user="alice",
                    kind="web_search_approval",
                    risk_level="medium",
                    summary="Approve live web search for EU AI Act 2026",
                    preview_payload={"query": "EU AI Act 2026"},
                    expires_at=datetime.now(UTC) + timedelta(hours=1),
                ),
            )

            # 17. Knowledge Documents + pagination
            for idx in range(3):
                await doc_repo.create(
                    ws_a.id,
                    KnowledgeDocumentCreate(
                        owner_user_id="alice",
                        visibility="workspace",
                        file_name=f"policy-{idx}.pdf",
                        mime_type="application/pdf",
                        storage_key=f"alpha/{idx}/policy.pdf",
                        file_sha256=hashlib.sha256(f"doc-{idx}".encode()).hexdigest(),
                        size_bytes=1024 + idx,
                    ),
                )

            # Workspace isolation checks: Beta cannot see Alpha's records!
            assert await agent_repo.get_by_id(ws_b.id, agent.id) is None
            assert await exec_repo.get_by_id(ws_b.id, execution.id) is None
            assert await approval_repo.get_by_id(ws_b.id, approval.id) is None

            # Pagination checks
            page1 = await doc_repo.list_page(ws_a.id, PageParams(limit=2, offset=0))
            page2 = await doc_repo.list_page(ws_a.id, PageParams(limit=2, offset=2))
            assert page1.total == 3 and len(page1.items) == 2 and page1.has_more is True
            assert page2.total == 3 and len(page2.items) == 1 and page2.has_more is False

            # Soft delete hides record from default query but preserves row
            deleted = await doc_repo.soft_delete(ws_a.id, page1.items[0].id)
            assert deleted is True
            after_delete = await doc_repo.list_page(ws_a.id, PageParams(limit=10, offset=0))
            with_deleted = await doc_repo.list_page(ws_a.id, PageParams(limit=10, offset=0), include_deleted=True)
            assert after_delete.total == 2
            assert with_deleted.total == 3

            # Atomic HITL decide_once prevents duplicate resolution
            decided = await approval_repo.decide_once(
                ws_a.id, approval.id, action="approve", decided_by="alice", reason="Verified scope"
            )
            assert decided.status == "APPROVED"
            with pytest.raises(ConflictError):
                await approval_repo.decide_once(
                    ws_a.id, approval.id, action="reject", decided_by="alice"
                )

            ws_a_id, exec_id, conv_id, agent_id, msg_id = ws_a.id, execution.id, conv.id, agent.id, msg.id
    finally:
        # Simulate full application shutdown / restart!
        await db.dispose()

    # Reopen brand-new DatabaseManager against the exact same persistent file
    restarted_db = _db_manager(db_file)
    try:
        async with restarted_db.session_scope() as session:
            exec_repo = ExecutionRepository(session)
            reloaded = await exec_repo.get_by_id(ws_a_id, exec_id)
            assert reloaded is not None
            assert reloaded.status == "WAITING_HITL"
            assert reloaded.checkpoint_ref == "lg:thread:policy-01:cp-004"
            assert reloaded.state_snapshot["pending_tool"] == "web_search"

            events = await exec_repo.list_events(ws_a_id, exec_id)
            assert [e.event_type for e in events] == ["node.started", "hitl.required"]

            logs = (await session.execute(select(ExecutionLog).where(ExecutionLog.execution_id == exec_id))).scalars().all()
            assert len(logs) == 1 and "Paused for web approval" in logs[0].message

            versions = (await session.execute(select(AgentVersion).where(AgentVersion.agent_id == agent_id))).scalars().all()
            assert len(versions) == 2

            reloaded_msg = (await session.execute(select(Message).where(Message.id == msg_id))).scalar_one()
            assert reloaded_msg.conversation_id == conv_id
    finally:
        await restarted_db.dispose()


@pytest.mark.asyncio
async def test_transaction_rollback_and_constraints(tmp_path: Path) -> None:
    db_file = tmp_path / "rollback.db"
    up = _run_alembic(_sqlite_url(db_file), "upgrade", "head")
    assert up.returncode == 0, up.stderr

    db = _db_manager(db_file)
    try:
        # Rollback ensures nothing persists when an error fires mid-transaction
        with pytest.raises(RuntimeError, match="forced failure"):
            async with db.session_scope() as session:
                await WorkspaceRepository(session).create(WorkspaceCreate(slug="temp-ws", name="Temp WS"))
                raise RuntimeError("forced failure")

        async with db.session_scope() as session:
            assert (await WorkspaceRepository(session).list_page()).total == 0

        # Unique slug constraint enforced by DB
        async with db.session_scope() as session:
            await WorkspaceRepository(session).create(WorkspaceCreate(slug="unique-ws", name="Unique WS"))
        with pytest.raises(IntegrityError):
            async with db.session_scope() as session:
                await WorkspaceRepository(session).create(WorkspaceCreate(slug="unique-ws", name="Duplicate WS"))

        # Validation rejects invalid temperature / self-loop workflow edge
        with pytest.raises(ValidationError):
            AgentConfigInput(system_prompt="hi", temperature=5.0)
        same_id = "11111111-1111-1111-1111-111111111111"
        with pytest.raises(ValidationError):
            WorkflowEdgeCreate(edge_key="bad", source_node_id=same_id, target_node_id=same_id)

        # Foreign-key violation rejected by DB
        import uuid

        with pytest.raises(IntegrityError):
            async with db.session_scope() as session:
                session.add(
                    Agent(
                        workspace_id=uuid.uuid4(),
                        slug="orphan-agent",
                        name="Orphan",
                    )
                )
                await session.flush()
    finally:
        await db.dispose()
