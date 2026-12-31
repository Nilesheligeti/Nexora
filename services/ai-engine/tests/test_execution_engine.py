"""Unit and integration tests for the LangGraph multi-agent execution engine."""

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
from app.engine.config_loader import AgentConfigLoader, AgentConfigSpec
from app.engine.executor import BaseAgent
from app.engine.graph import ExecutionEngine
from app.engine.registry import AgentRegistry, build_default_registry
from app.engine.state import AgentArtifact, TaskSpec
from app.engine.supervisor import SupervisorAgent
from app.main import create_app

_SECRET = "test-internal-secret-value-at-least-32-chars"


class _SlowEchoAgent(BaseAgent):
    def __init__(self, agent_id: str, delay_s: float) -> None:
        self.spec = AgentConfigSpec(
            agent_id=agent_id,
            name=f"Slow {agent_id}",
            capabilities=["parallel_test"],
            timeout_seconds=5.0,
            max_retries=0,
        )
        self.delay_s = delay_s
        self.events: list[tuple[str, float]] = []

    async def run(self, task: TaskSpec, shared_context: dict[str, Any]) -> AgentArtifact:
        self.events.append((f"start:{self.spec.agent_id}", time.perf_counter()))
        await asyncio.sleep(self.delay_s)
        self.events.append((f"end:{self.spec.agent_id}", time.perf_counter()))
        return AgentArtifact(
            task_id=task.task_id,
            agent_id=self.spec.agent_id,
            summary=f"{self.spec.agent_id} finished",
            output={"agent": self.spec.agent_id},
        )


class _FlakyAgent(BaseAgent):
    def __init__(self, fail_times: int) -> None:
        self.spec = AgentConfigSpec(
            agent_id="flaky_agent",
            name="Flaky Agent",
            capabilities=["flaky"],
            timeout_seconds=1.0,
            max_retries=2,
            retry_backoff_seconds=0.01,
            fallback_agent_id="general_agent",
        )
        self.fail_times = fail_times
        self.calls = 0

    async def run(self, task: TaskSpec, shared_context: dict[str, Any]) -> AgentArtifact:
        self.calls += 1
        if self.calls <= self.fail_times:
            raise RuntimeError(f"Transient failure #{self.calls}")
        return AgentArtifact(
            task_id=task.task_id,
            agent_id=self.spec.agent_id,
            summary=f"Succeeded on attempt {self.calls}",
            output={"attempts": self.calls},
        )


class _TimeoutAgent(BaseAgent):
    spec = AgentConfigSpec(
        agent_id="timeout_agent",
        name="Timeout Agent",
        capabilities=["slow"],
        timeout_seconds=0.08,
        max_retries=0,
        fallback_agent_id="general_agent",
    )

    async def run(self, task: TaskSpec, shared_context: dict[str, Any]) -> AgentArtifact:
        await asyncio.sleep(1.0)
        return AgentArtifact(task_id=task.task_id, agent_id="timeout_agent", summary="never")


@pytest.mark.asyncio
async def test_routing_and_conditional_execution() -> None:
    engine = ExecutionEngine()

    # Greeting skips verification node
    greet = await engine.invoke(run_id="r-greet", query="hello!")
    assert greet["intent"] == "greeting"
    assert greet["status"] == "COMPLETED"
    assert greet["verification_report"] == {}
    assert all(step["node"] != "verify" for step in greet["trace_steps"])

    # Clarify routes to clarification_agent and skips verification
    clarify = await engine.invoke(run_id="r-clarify", query="help?")
    assert clarify["intent"] == "clarify"
    assert clarify["artifacts"][0]["agent_id"] == "clarification_agent"

    # Math routes to math_agent and triggers conditional verification
    math_res = await engine.invoke(run_id="r-math", query="Calculate 17 percent of 850")
    assert math_res["intent"] == "math"
    assert "144.5" in math_res["final_response"]
    assert math_res["verification_report"]["passed"] is True


@pytest.mark.asyncio
async def test_dynamic_delegation_and_sequential_multi_step() -> None:
    engine = ExecutionEngine()
    docs = [
        {
            "title": "Q4 Security Policy",
            "source": "policy.pdf#p3",
            "content": "Annual cloud budget is 850 thousand USD with 17 percent reserved for security compliance.",
        }
    ]
    res = await engine.invoke(
        run_id="r-multi",
        query="Analyze our security policy budget and calculate 17 percent of 850",
        shared_context={"documents": docs},
    )
    assert res["intent"] == "multi_step"
    assert res["status"] == "COMPLETED"
    agents_run = [a["agent_id"] for a in res["artifacts"]]
    # Wave 1 ran rag_agent + math_agent concurrently; Wave 2 ran analysis_agent sequentially!
    assert "rag_agent" in agents_run
    assert "math_agent" in agents_run
    assert "analysis_agent" in agents_run
    assert "144.5" in res["final_response"]
    assert "Q4 Security Policy" in res["final_response"]
    assert res["verification_report"]["passed"] is True


@pytest.mark.asyncio
async def test_parallel_execution_runs_concurrently_and_merges_state() -> None:
    registry = build_default_registry()
    a1 = _SlowEchoAgent("worker_a", 0.25)
    a2 = _SlowEchoAgent("worker_b", 0.25)
    registry.register(a1)
    registry.register(a2)

    async def custom_planner(state, specs):
        return [
            TaskSpec(task_id="t1", agent_id="worker_a", goal="Part A"),
            TaskSpec(task_id="t2", agent_id="worker_b", goal="Part B"),
        ]

    supervisor = SupervisorAgent(registry, llm_planner=custom_planner)
    engine = ExecutionEngine(registry=registry, supervisor=supervisor)

    started = time.perf_counter()
    res = await engine.invoke(run_id="r-par", query="Run both parallel tasks")
    elapsed = time.perf_counter() - started

    assert elapsed < 0.45, f"Expected parallel execution (<0.45s), got {elapsed:.2f}s"
    assert sorted(res["completed_task_ids"]) == ["t1", "t2"]
    assert len(res["artifacts"]) == 2
    assert "artifact:t1" in res["shared_context"]
    assert "artifact:t2" in res["shared_context"]
    assert res["execution_mode"] == "parallel"


@pytest.mark.asyncio
async def test_retry_timeout_and_error_recovery() -> None:
    registry = build_default_registry()
    flaky = _FlakyAgent(fail_times=2)
    timeout_ag = _TimeoutAgent()
    registry.register(flaky)
    registry.register(timeout_ag)

    # Flaky recovers via retry (succeeds on 3rd attempt)
    retry_engine = ExecutionEngine(registry=registry)
    retry_res = await retry_engine.invoke(run_id="r-retry", query="Run flaky", pinned_agent_id="flaky_agent")
    assert flaky.calls == 3
    assert retry_res["artifacts"][0]["attempts"] == 3
    assert "Succeeded on attempt 3" in retry_res["final_response"]

    # Timeout recovers via fallback_agent_id=general_agent
    to_res = await retry_engine.invoke(run_id="r-timeout", query="Run slow", pinned_agent_id="timeout_agent")
    assert any(e["error_type"] == "TimeoutError" for e in to_res["errors"])
    assert any(t["status"] == "recovered" for t in to_res["trace_steps"])
    assert to_res["artifacts"][0]["agent_id"] == "general_agent"


@pytest.mark.asyncio
async def test_persistent_checkpoint_survives_engine_restart(tmp_path: Path) -> None:
    ckpt_file = tmp_path / "engine_ckpts.db"

    async with open_checkpointer(sqlite_path=str(ckpt_file)) as (saver, backend):
        assert backend.startswith("sqlite:")
        engine1 = ExecutionEngine(checkpointer=saver)
        out = await engine1.invoke(run_id="r-persist-1", query="Calculate 25 * 16")
        assert "400" in out["final_response"]

    # Simulate process restart with brand-new ExecutionEngine reading same SQLite file
    async with open_checkpointer(sqlite_path=str(ckpt_file)) as (saver2, _):
        engine2 = ExecutionEngine(checkpointer=saver2)
        loaded = await engine2.get_checkpoint_state("r-persist-1")
        assert loaded is not None
        assert loaded["values"]["status"] == "COMPLETED"
        assert "400" in loaded["values"]["final_response"]


def test_config_loader_from_dict() -> None:
    spec = AgentConfigLoader.from_dict(
        {
            "agent_id": "custom_policy",
            "name": "Custom Policy Agent",
            "capabilities": ["compliance"],
            "max_retries": 3,
        }
    )
    assert spec.agent_id == "custom_policy"
    assert spec.max_retries == 3


def test_fastapi_invoke_and_monitor_endpoints(tmp_path: Path) -> None:
    settings = EngineSettings(
        app_env="test",
        log_json=False,
        internal_service_secret=_SECRET,
        database_url="",
        ollama_base_url="",
        checkpoint_sqlite_path=str(tmp_path / "api_engine_ckpt.db"),
        cache_use_redis=False,
    )
    app = create_app(settings)
    token = mint_internal_token(_SECRET, scopes=("runs:execute", "health:read"))
    headers = {"Authorization": f"Bearer {token}"}

    with TestClient(app) as client:
        agents = client.get("/internal/v1/agents", headers=headers)
        assert agents.status_code == 200
        assert len(agents.json()["agents"]) >= 6

        run = client.post(
            "/internal/v1/runs",
            headers=headers,
            json={
                "run_id": "run-live-demo",
                "input_query": "Analyze our cloud security document and compute 15 percent of 600",
                "options": {
                    "documents": [
                        {
                            "title": "Cloud Security Handbook",
                            "source": "cloud.md",
                            "content": "Annual cloud spend is 600k with a 15 percent security reserve.",
                        }
                    ]
                },
            },
        )
        assert run.status_code == 200, run.text
        body = run.json()
        assert body["status"] == "COMPLETED"
        assert body["intent"] == "multi_step"
        assert "90" in body["final_response"]
        assert body["verification_report"]["passed"] is True

        monitored = client.get("/internal/v1/runs/run-live-demo", headers=headers)
        assert monitored.status_code == 200
        assert monitored.json()["checkpoint_id"] is not None
        assert monitored.json()["status"] == "COMPLETED"
