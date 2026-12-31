"""Comprehensive tests for all 7 LangGraph orchestration patterns, HITL, failures/retries, cancellation, and SSE."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Any

import pytest
from agentforge_common.internal_auth import mint_internal_token
from fastapi.testclient import TestClient

from app.config import EngineSettings
from app.engine.checkpointer import open_checkpointer
from app.engine.config_loader import AgentConfigSpec
from app.engine.executor import BaseAgent
from app.engine.graph import ExecutionEngine
from app.engine.orchestration import (
    WorkflowDefinition,
    WorkflowEdgeSpec,
    WorkflowNodeSpec,
    validate_workflow_definition,
)
from app.engine.registry import build_default_registry
from app.engine.state import AgentArtifact, TaskSpec
from app.engine.supervisor import SupervisorAgent
from app.main import create_app

_SECRET = "test-internal-secret-value-at-least-32-chars"


class _TimedWorker(BaseAgent):
    def __init__(self, agent_id: str, delay_s: float = 0.0) -> None:
        self.spec = AgentConfigSpec(
            agent_id=agent_id,
            name=agent_id,
            capabilities=["research"],
            timeout_seconds=5.0,
            max_retries=0,
        )
        self.delay_s = delay_s

    async def run(self, task: TaskSpec, shared_context: dict[str, Any]) -> AgentArtifact:
        if self.delay_s > 0:
            await asyncio.sleep(self.delay_s)
        return AgentArtifact(
            task_id=task.task_id,
            agent_id=self.spec.agent_id,
            summary=f"{self.spec.agent_id} ok",
            output={"ok": True},
        )


class _FlakyThenSuccessAgent(BaseAgent):
    def __init__(self) -> None:
        self.spec = AgentConfigSpec(
            agent_id="flaky_researcher",
            name="Flaky Researcher",
            capabilities=["research"],
            timeout_seconds=2.0,
            max_retries=2,
            retry_backoff_seconds=0.01,
            fallback_agent_id="general_agent",
        )
        self.attempts = 0

    async def run(self, task: TaskSpec, shared_context: dict[str, Any]) -> AgentArtifact:
        self.attempts += 1
        if self.attempts < 2:
            raise RuntimeError("transient network hiccup")
        return AgentArtifact(
            task_id=task.task_id,
            agent_id=self.spec.agent_id,
            summary="flaky succeeded on retry",
            output={"attempts": self.attempts},
        )


class _AlwaysFailAgent(BaseAgent):
    spec = AgentConfigSpec(
        agent_id="broken_agent",
        name="Broken Agent",
        capabilities=["broken"],
        timeout_seconds=1.0,
        max_retries=1,
        retry_backoff_seconds=0.01,
        fallback_agent_id="general_agent",
    )

    async def run(self, task: TaskSpec, shared_context: dict[str, Any]) -> AgentArtifact:
        raise RuntimeError("permanent downstream outage")


def test_workflow_definition_validation_and_parallel_waves() -> None:
    registered = {"safety_agent", "web_research_agent", "rag_agent", "knowledge_graph_agent", "response_generation_agent"}
    valid_wf = WorkflowDefinition(
        workflow_id="wf-research",
        name="Research Pipeline",
        nodes=[
            WorkflowNodeSpec(node_key="start", node_type="start", label="Start"),
            WorkflowNodeSpec(node_key="web", node_type="agent", label="Web", agent_id="web_research_agent", depends_on=["start"]),
            WorkflowNodeSpec(node_key="rag", node_type="agent", label="RAG", agent_id="rag_agent", depends_on=["start"]),
            WorkflowNodeSpec(node_key="kg", node_type="agent", label="KG", agent_id="knowledge_graph_agent", depends_on=["start"]),
            WorkflowNodeSpec(
                node_key="synth",
                node_type="agent",
                label="Synth",
                agent_id="response_generation_agent",
                depends_on=["web", "rag", "kg"],
            ),
        ],
    )
    report = validate_workflow_definition(valid_wf, registered_agent_ids=registered)
    assert report.valid is True
    assert report.topological_waves == [["start"], ["kg", "rag", "web"], ["synth"]]

    cyclic_wf = WorkflowDefinition(
        workflow_id="wf-bad",
        name="Cyclic",
        nodes=[
            WorkflowNodeSpec(node_key="start", node_type="start", label="Start"),
            WorkflowNodeSpec(node_key="a", node_type="agent", label="A", agent_id="nonexistent_agent"),
            WorkflowNodeSpec(node_key="b", node_type="agent", label="B"),
        ],
        edges=[
            WorkflowEdgeSpec(edge_key="e1", source_key="start", target_key="a"),
            WorkflowEdgeSpec(edge_key="e2", source_key="a", target_key="b"),
            WorkflowEdgeSpec(edge_key="e3", source_key="b", target_key="a"),
        ],
    )
    bad = validate_workflow_definition(cyclic_wf, registered_agent_ids=registered)
    assert bad.valid is False
    codes = {e["code"] for e in bad.errors}
    assert "CYCLE_DETECTED" in codes
    assert "UNKNOWN_AGENT" in codes


@pytest.mark.asyncio
async def test_dynamic_parallel_web_rag_kg_workflow() -> None:
    async def _search(query: str, limit: int):
        return [{"title": "AI 2026 Digest", "url": "https://example.org/2026", "snippet": "Agent orchestration advances."}]

    registry = build_default_registry(web_search_fn=_search)
    engine = ExecutionEngine(registry=registry)

    res = await engine.invoke(
        run_id="wf-example-parallel",
        query="Research the latest developments in AI and our architecture.",
        shared_context={
            "auto_approve_web": True,
            "documents": [
                {
                    "title": "AgentForge Architecture",
                    "source": "arch.md",
                    "content": "Gateway calls Engine. Engine uses Postgres for checkpoints.",
                }
            ],
        },
    )
    assert res["status"] == "COMPLETED"
    agents_used = [a["agent_id"] for a in res["artifacts"]]
    for expected in ("web_research_agent", "rag_agent", "knowledge_graph_agent"):
        assert expected in agents_used, f"Expected {expected} in {agents_used}"
    assert res["verification_report"]["passed"] is True

    # Confirm supervisor emitted a parallel/hybrid fan-out batch containing all 3 research workers
    history = engine.event_bus.get_history("wf-example-parallel")
    parallel_plans = [
        ev for ev in history
        if ev.event_type == "supervisor.plan"
        and ev.payload.get("action") == "dispatch"
        and ev.payload.get("execution_mode") in {"parallel", "hybrid"}
    ]
    assert len(parallel_plans) == 1
    assert set(parallel_plans[0].payload["batch_agents"]) == {
        "web_research_agent",
        "rag_agent",
        "knowledge_graph_agent",
    }


@pytest.mark.asyncio
async def test_hierarchical_multi_agent_delegation() -> None:
    engine = ExecutionEngine()
    res = await engine.invoke(
        run_id="wf-hierarchical",
        query="Run full quantitative and policy review",
        shared_context={
            "hierarchical_teams": [
                {"name": "evidence_team", "agents": ["rag_agent", "knowledge_graph_agent"], "query": "Gateway Postgres"},
                {"name": "quant_team", "agents": ["math_agent"], "query": "Calculate 20 percent of 500"},
            ],
            "documents": [{"title": "Arch", "content": "Gateway calls Engine. Engine depends on Postgres."}],
        },
    )
    assert res["status"] == "COMPLETED"
    leads = [a for a in res["artifacts"] if a["agent_id"] == "hierarchical_lead"]
    assert len(leads) == 2
    assert any("evidence_team" in a["summary"] for a in leads)
    assert any("100" in a["summary"] for a in leads)


@pytest.mark.asyncio
async def test_native_hitl_interrupt_and_resume_approve_and_reject(tmp_path: Path) -> None:
    async def _search(query: str, limit: int):
        return [{"title": "Verified Web Result", "url": "https://example.org/hitl", "snippet": "Fresh data."}]

    ckpt_file = tmp_path / "hitl_ckpts.db"
    async with open_checkpointer(sqlite_path=str(ckpt_file)) as (saver, _):
        registry = build_default_registry(web_search_fn=_search)
        engine = ExecutionEngine(registry=registry, checkpointer=saver)

        # Case A: Pause at HITL -> Approve -> Continues to web_research_agent -> COMPLETED
        paused = await engine.invoke(
            run_id="hitl-approve",
            query="Research the latest developments in AI.",
            shared_context={"require_web_approval": True},
        )
        assert paused["status"] == "WAITING_HITL"
        assert paused["interrupt_payload"]["kind"] == "web_search_approval"

        resumed = await engine.resume(
            run_id="hitl-approve",
            decision={"action": "approve", "reason": "Looks safe"},
        )
        assert resumed["status"] == "COMPLETED"
        assert "Verified Web Result" in resumed["final_response"]

        # Case B: Pause at HITL -> Reject -> Web search skipped
        paused_b = await engine.invoke(
            run_id="hitl-reject",
            query="Research the latest developments in AI.",
            shared_context={"require_web_approval": True},
        )
        assert paused_b["status"] == "WAITING_HITL"
        resumed_b = await engine.resume(
            run_id="hitl-reject",
            decision={"action": "reject", "reason": "Skip live web search"},
        )
        assert resumed_b["status"] == "COMPLETED"
        assert "skipped because human approval was rejected" in resumed_b["final_response"].lower()


@pytest.mark.asyncio
async def test_complex_workflow_with_flaky_retry_and_permanent_failure_recovery() -> None:
    registry = build_default_registry()
    flaky = _FlakyThenSuccessAgent()
    broken = _AlwaysFailAgent()
    healthy = _TimedWorker("healthy_worker", delay_s=0.1)
    registry.register(flaky)
    registry.register(broken)
    registry.register(healthy)

    async def _planner(state, specs):
        return [
            TaskSpec(task_id="t_flaky", agent_id="flaky_researcher", goal="flaky"),
            TaskSpec(task_id="t_broken", agent_id="broken_agent", goal="broken"),
            TaskSpec(task_id="t_ok", agent_id="healthy_worker", goal="ok"),
        ]

    engine = ExecutionEngine(registry=registry, supervisor=SupervisorAgent(registry, llm_planner=_planner))
    started = time.perf_counter()
    res = await engine.invoke(run_id="wf-complex-recovery", query="Complex mixed reliability workflow")
    elapsed = time.perf_counter() - started

    assert res["status"] == "COMPLETED"
    assert elapsed < 0.8
    assert flaky.attempts == 2
    assert sorted(res["completed_task_ids"]) == ["t_broken", "t_flaky", "t_ok"]
    assert any(t["status"] == "recovered" for t in res["trace_steps"])
    assert len(res["errors"]) == 1  # Only permanent failure recorded after fallback recovery
    events = [ev.event_type for ev in engine.event_bus.get_history("wf-complex-recovery")]
    assert "worker.retry" in events
    assert "worker.recovered" in events
    assert "run.completed" in events


@pytest.mark.asyncio
async def test_cancellation_stops_execution_cleanly() -> None:
    engine = ExecutionEngine()
    engine.cancellations.cancel("run-cancel-me")
    # Direct graph execution with pre-cancelled run_id halts at safety_check
    res = await engine.graph.ainvoke(
        {
            "run_id": "run-cancel-me",
            "query": "Research the latest developments in AI.",
            "shared_context": {},
            "artifacts": [],
            "trace_steps": [],
            "errors": [],
            "completed_task_ids": [],
            "metadata": {},
        },
        config={"configurable": {"thread_id": "run-cancel-me"}},
    )
    assert res["status"] == "CANCELLED"
    assert res["route"] == "cancelled"


def test_fastapi_sse_events_hitl_resume_and_workflow_validate(tmp_path: Path) -> None:
    settings = EngineSettings(
        app_env="test",
        log_json=False,
        internal_service_secret=_SECRET,
        database_url="",
        ollama_base_url="",
        checkpoint_sqlite_path=str(tmp_path / "sse_ckpt.db"),
        cache_use_redis=False,
    )
    app = create_app(settings)
    token = mint_internal_token(_SECRET, scopes=("runs:execute", "runs:resume", "runs:cancel"))
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        # 1. Validate workflow DAG
        val = client.post(
            "/internal/v1/workflows/validate",
            headers=headers,
            json={
                "workflow_id": "wf1",
                "name": "Simple",
                "nodes": [
                    {"node_key": "s", "node_type": "start", "label": "Start"},
                    {"node_key": "r", "node_type": "agent", "label": "RAG", "agent_id": "rag_agent", "depends_on": ["s"]},
                ],
            },
        )
        assert val.status_code == 200 and val.json()["valid"] is True

        # 2. Invoke run that completes immediately and replay SSE stream
        run = client.post(
            "/internal/v1/runs",
            headers=headers,
            json={"run_id": "sse-run-1", "input_query": "Calculate 12 * 12"},
        )
        assert run.status_code == 200 and run.json()["status"] == "COMPLETED"

        sse = client.get("/internal/v1/runs/sse-run-1/events", headers=headers)
        assert sse.status_code == 200
        assert "event: run.completed" in sse.text
        assert "event: supervisor.plan" in sse.text

        # 3. Pause via native HITL interrupt and resume via /resume endpoint
        paused = client.post(
            "/internal/v1/runs",
            headers=headers,
            json={"run_id": "sse-hitl-1", "input_query": "Research the latest developments in AI."},
        )
        assert paused.status_code == 200
        assert paused.json()["status"] == "WAITING_HITL"

        resumed = client.post(
            "/internal/v1/runs/sse-hitl-1/resume",
            headers=headers,
            json={"action": "reject", "reason": "Offline test"},
        )
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "COMPLETED"
