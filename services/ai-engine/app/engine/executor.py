"""Independent AgentExecutor with timeout handling, retries, and error recovery."""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any

from app.engine.config_loader import AgentConfigSpec
from app.engine.state import AgentArtifact, ErrorRecord, TaskSpec, TraceStep


class BaseAgent(ABC):
    """Contract implemented by every independently testable AgentForge agent."""

    spec: AgentConfigSpec

    @abstractmethod
    async def run(self, task: TaskSpec, shared_context: dict[str, Any]) -> AgentArtifact:
        """Execute a single delegated task and return a typed AgentArtifact."""


@dataclass
class ExecutionOutcome:
    ok: bool
    artifact: AgentArtifact | None
    trace: TraceStep
    error: ErrorRecord | None = None
    context_update: dict[str, Any] | None = None


class AgentExecutor:
    """Executes an agent with per-agent timeout, bounded retries, and graceful recovery."""

    def __init__(self, registry) -> None:
        self.registry = registry

    async def execute(
        self,
        task: TaskSpec,
        shared_context: dict[str, Any],
        *,
        allow_fallback: bool = True,
    ) -> ExecutionOutcome:
        agent = self.registry.get(task.agent_id)
        if agent is None:
            err = ErrorRecord(
                task_id=task.task_id,
                agent_id=task.agent_id,
                error_type="AGENT_NOT_FOUND",
                message=f"Agent '{task.agent_id}' is not registered or disabled.",
                recoverable=bool(task.fallback_agent_id),
            )
            trace = TraceStep(
                node="execute_worker",
                agent_id=task.agent_id,
                task_id=task.task_id,
                status="failed",
                detail=err.message,
            )
            if allow_fallback and task.fallback_agent_id:
                return await self._run_fallback(task, shared_context, task.fallback_agent_id, err)
            return ExecutionOutcome(ok=False, artifact=None, trace=trace, error=err)

        spec = agent.spec
        max_attempts = max(1, spec.max_retries + 1)
        last_exc: Exception | None = None
        started_total = time.perf_counter()

        for attempt in range(1, max_attempts + 1):
            try:
                artifact = await asyncio.wait_for(
                    agent.run(task, shared_context),
                    timeout=spec.timeout_seconds,
                )
                elapsed_ms = round((time.perf_counter() - started_total) * 1000, 2)
                artifact.latency_ms = elapsed_ms
                artifact.attempts = attempt
                trace = TraceStep(
                    node="execute_worker",
                    agent_id=spec.agent_id,
                    task_id=task.task_id,
                    status="completed",
                    latency_ms=elapsed_ms,
                    attempts=attempt,
                    detail=artifact.summary[:160],
                )
                return ExecutionOutcome(
                    ok=True,
                    artifact=artifact,
                    trace=trace,
                    context_update={f"artifact:{task.task_id}": artifact.model_dump()},
                )
            except asyncio.TimeoutError as exc:
                last_exc = TimeoutError(
                    f"Agent '{spec.agent_id}' timed out after {spec.timeout_seconds}s"
                )
                _ = exc
            except Exception as exc:
                last_exc = exc

            if attempt < max_attempts and spec.retry_backoff_seconds > 0:
                await asyncio.sleep(spec.retry_backoff_seconds * (2 ** (attempt - 1)))

        elapsed_ms = round((time.perf_counter() - started_total) * 1000, 2)
        error_rec = ErrorRecord(
            task_id=task.task_id,
            agent_id=spec.agent_id,
            error_type=type(last_exc).__name__ if last_exc else "ExecutionError",
            message=str(last_exc) if last_exc else "Agent failed without exception details.",
            recoverable=bool(task.fallback_agent_id or spec.fallback_agent_id),
            attempts=max_attempts,
        )

        fallback_id = task.fallback_agent_id or spec.fallback_agent_id
        if allow_fallback and fallback_id and fallback_id != spec.agent_id:
            return await self._run_fallback(task, shared_context, fallback_id, error_rec)

        trace = TraceStep(
            node="execute_worker",
            agent_id=spec.agent_id,
            task_id=task.task_id,
            status="failed",
            latency_ms=elapsed_ms,
            attempts=max_attempts,
            detail=error_rec.message[:200],
        )
        return ExecutionOutcome(ok=False, artifact=None, trace=trace, error=error_rec)

    async def _run_fallback(
        self,
        original_task: TaskSpec,
        shared_context: dict[str, Any],
        fallback_agent_id: str,
        original_error: ErrorRecord,
    ) -> ExecutionOutcome:
        fallback_task = TaskSpec(
            task_id=original_task.task_id,
            agent_id=fallback_agent_id,
            goal=f"[Fallback after {original_task.agent_id} error] {original_task.goal}",
            payload={**original_task.payload, "recovered_from": original_error.model_dump()},
        )
        outcome = await self.execute(fallback_task, shared_context, allow_fallback=False)
        if outcome.ok:
            outcome.trace.status = "recovered"
            outcome.trace.detail = (
                f"Recovered via {fallback_agent_id} after {original_error.error_type}: "
                f"{outcome.trace.detail}"
            )
            outcome.error = original_error
        return outcome
