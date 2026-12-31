"""Typed shared execution state and reducers for safe parallel LangGraph execution."""

from __future__ import annotations

import operator
from typing import Annotated, Any, Literal, TypedDict

from pydantic import BaseModel, Field

RunStatus = Literal[
    "QUEUED",
    "RUNNING",
    "WAITING_HITL",
    "VERIFYING",
    "COMPLETED",
    "CANCELLED",
    "FAILED",
]


def _merge_dicts(left: dict[str, Any] | None, right: dict[str, Any] | None) -> dict[str, Any]:
    merged = dict(left or {})
    if right:
        merged.update(right)
    return merged


def _merge_completed_tasks(left: list[str] | None, right: list[str] | None) -> list[str]:
    seen: list[str] = []
    for item in (*(left or ()), *(right or ())):
        if item not in seen:
            seen.append(item)
    return seen


class TaskSpec(BaseModel):
    task_id: str
    agent_id: str
    goal: str
    depends_on: list[str] = Field(default_factory=list)
    payload: dict[str, Any] = Field(default_factory=dict)
    fallback_agent_id: str | None = None
    priority: int = 0


class AgentArtifact(BaseModel):
    task_id: str
    agent_id: str
    summary: str
    output: dict[str, Any] = Field(default_factory=dict)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    confidence: float = 1.0
    latency_ms: float = 0.0
    attempts: int = 1


class TraceStep(BaseModel):
    node: str
    agent_id: str | None = None
    task_id: str | None = None
    status: Literal["completed", "failed", "recovered", "skipped"] = "completed"
    latency_ms: float = 0.0
    attempts: int = 1
    detail: str = ""


class ErrorRecord(BaseModel):
    task_id: str | None = None
    agent_id: str | None = None
    error_type: str
    message: str
    recoverable: bool = True
    attempts: int = 1


class ExecutionState(TypedDict, total=False):
    # Identity & metadata
    run_id: str
    workspace_id: str
    user_id: str
    thread_id: str
    status: RunStatus
    query: str
    pinned_agent_id: str | None

    # Classification & routing
    intent: str
    intent_confidence: float
    intent_reason: str
    route: str
    requires_verification: bool
    needs_parallel: bool

    # Supervisor planning & delegation
    plan: list[dict[str, Any]]
    active_batch: list[dict[str, Any]]
    completed_task_ids: Annotated[list[str], _merge_completed_tasks]
    supervisor_iteration: int
    max_iterations: int
    execution_mode: str  # direct | sequential | parallel | hybrid | clarify

    # Shared state updated safely by concurrent workers via reducers
    shared_context: Annotated[dict[str, Any], _merge_dicts]
    artifacts: Annotated[list[dict[str, Any]], operator.add]
    trace_steps: Annotated[list[dict[str, Any]], operator.add]
    errors: Annotated[list[dict[str, Any]], operator.add]

    # Worker payload (injected by LangGraph Send() for parallel fan-out)
    current_task: dict[str, Any] | None

    # Recovery, synthesis & verification
    final_response: str
    verification_report: dict[str, Any]
    metadata: Annotated[dict[str, Any], _merge_dicts]


def create_initial_state(
    *,
    run_id: str,
    query: str,
    workspace_id: str = "default",
    user_id: str = "anonymous",
    thread_id: str | None = None,
    pinned_agent_id: str | None = None,
    max_iterations: int = 5,
    shared_context: dict[str, Any] | None = None,
) -> ExecutionState:
    return {
        "run_id": run_id,
        "workspace_id": workspace_id,
        "user_id": user_id,
        "thread_id": thread_id or run_id,
        "status": "RUNNING",
        "query": query.strip(),
        "pinned_agent_id": pinned_agent_id,
        "intent": "unknown",
        "intent_confidence": 0.0,
        "intent_reason": "",
        "route": "",
        "requires_verification": False,
        "needs_parallel": False,
        "plan": [],
        "active_batch": [],
        "completed_task_ids": [],
        "supervisor_iteration": 0,
        "max_iterations": max(1, min(int(max_iterations), 12)),
        "execution_mode": "hybrid",
        "shared_context": dict(shared_context or {}),
        "artifacts": [],
        "trace_steps": [],
        "errors": [],
        "current_task": None,
        "final_response": "",
        "verification_report": {},
        "metadata": {},
    }
