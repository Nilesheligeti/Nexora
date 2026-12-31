"""Advanced orchestration primitives: workflow validation, cancellation, and real-time SSE event bus."""

from __future__ import annotations

import asyncio
import json
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# 1. Workflow Validation & Dependency Management
# ---------------------------------------------------------------------------
class WorkflowNodeSpec(BaseModel):
    node_key: str = Field(min_length=1, max_length=80)
    node_type: str = Field(min_length=1, max_length=40)
    label: str = Field(min_length=1, max_length=160)
    agent_id: str | None = None
    depends_on: list[str] = Field(default_factory=list)


class WorkflowEdgeSpec(BaseModel):
    edge_key: str = Field(min_length=1, max_length=80)
    source_key: str = Field(min_length=1, max_length=80)
    target_key: str = Field(min_length=1, max_length=80)
    condition: str | None = None


class WorkflowDefinition(BaseModel):
    workflow_id: str = Field(min_length=1, max_length=100)
    name: str = Field(min_length=1, max_length=160)
    nodes: list[WorkflowNodeSpec]
    edges: list[WorkflowEdgeSpec] = Field(default_factory=list)


@dataclass
class WorkflowValidationReport:
    valid: bool
    errors: list[dict[str, str]] = field(default_factory=list)
    warnings: list[dict[str, str]] = field(default_factory=list)
    topological_waves: list[list[str]] = field(default_factory=list)


def validate_workflow_definition(
    definition: WorkflowDefinition,
    *,
    registered_agent_ids: set[str] | None = None,
) -> WorkflowValidationReport:
    """Validate workflow DAG, agent references, and compute parallel topological execution waves."""
    errors: list[dict[str, str]] = []
    warnings: list[dict[str, str]] = []

    if not definition.nodes:
        return WorkflowValidationReport(
            valid=False,
            errors=[{"code": "EMPTY_WORKFLOW", "message": "Workflow must define at least one node."}],
        )

    node_keys: set[str] = set()
    start_nodes: list[str] = []
    for node in definition.nodes:
        if node.node_key in node_keys:
            errors.append({"code": "DUPLICATE_NODE", "message": f"Duplicate node key '{node.node_key}'."})
        node_keys.add(node.node_key)
        if node.node_type == "start":
            start_nodes.append(node.node_key)
        if node.agent_id and registered_agent_ids is not None and node.agent_id not in registered_agent_ids:
            errors.append(
                {
                    "code": "UNKNOWN_AGENT",
                    "message": f"Node '{node.node_key}' references unregistered agent '{node.agent_id}'.",
                }
            )

    if len(start_nodes) != 1:
        errors.append(
            {
                "code": "INVALID_START_COUNT",
                "message": f"Expected exactly 1 start node, found {len(start_nodes)}.",
            }
        )

    adj: dict[str, set[str]] = defaultdict(set)
    indegree: dict[str, int] = {k: 0 for k in node_keys}

    def _add_edge(src: str, dst: str, label: str) -> None:
        if src not in node_keys:
            errors.append({"code": "UNKNOWN_SOURCE", "message": f"'{label}' references unknown source '{src}'."})
            return
        if dst not in node_keys:
            errors.append({"code": "UNKNOWN_TARGET", "message": f"'{label}' references unknown target '{dst}'."})
            return
        if src == dst:
            errors.append({"code": "SELF_LOOP", "message": f"'{label}' creates self-loop on '{src}'."})
            return
        if dst not in adj[src]:
            adj[src].add(dst)
            indegree[dst] += 1

    edge_keys: set[str] = set()
    for edge in definition.edges:
        if edge.edge_key in edge_keys:
            errors.append({"code": "DUPLICATE_EDGE", "message": f"Duplicate edge key '{edge.edge_key}'."})
        edge_keys.add(edge.edge_key)
        _add_edge(edge.source_key, edge.target_key, edge.edge_key)

    for node in definition.nodes:
        for dep in node.depends_on:
            _add_edge(dep, node.node_key, f"depends_on:{dep}->{node.node_key}")

    # Compute parallel topological waves via Kahn's algorithm
    waves: list[list[str]] = []
    remaining_indegree = dict(indegree)
    current_wave = sorted(k for k, deg in remaining_indegree.items() if deg == 0)
    visited = 0
    while current_wave:
        waves.append(current_wave)
        next_wave: list[str] = []
        for k in current_wave:
            visited += 1
            for nxt in sorted(adj.get(k, ())):
                remaining_indegree[nxt] -= 1
                if remaining_indegree[nxt] == 0:
                    next_wave.append(nxt)
        current_wave = sorted(next_wave)

    if visited < len(node_keys):
        errors.append({"code": "CYCLE_DETECTED", "message": "Workflow graph contains a cycle."})

    # Warn about unreachable nodes
    if len(start_nodes) == 1:
        seen: set[str] = set()
        q = deque([start_nodes[0]])
        while q:
            cur = q.popleft()
            if cur in seen:
                continue
            seen.add(cur)
            for nxt in adj.get(cur, ()):
                if nxt not in seen:
                    q.append(nxt)
        unreachable = sorted(node_keys - seen)
        if unreachable:
            warnings.append(
                {
                    "code": "UNREACHABLE_NODES",
                    "message": f"Unreachable from start: {', '.join(unreachable)}",
                }
            )

    return WorkflowValidationReport(
        valid=len(errors) == 0,
        errors=errors,
        warnings=warnings,
        topological_waves=waves if len(errors) == 0 else [],
    )


# ---------------------------------------------------------------------------
# 2. Cooperative Cancellation Registry
# ---------------------------------------------------------------------------
class CancellationRegistry:
    def __init__(self) -> None:
        self._cancelled: set[str] = set()

    def cancel(self, run_id: str) -> None:
        self._cancelled.add(run_id)

    def clear(self, run_id: str) -> None:
        self._cancelled.discard(run_id)

    def is_cancelled(self, run_id: str) -> bool:
        return run_id in self._cancelled


# ---------------------------------------------------------------------------
# 3. Real-Time Execution Event Bus (replay + live SSE subscriber stream)
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class ExecutionEventMessage:
    run_id: str
    seq: int
    event_type: str
    payload: dict[str, Any]
    timestamp: str

    def to_sse(self) -> str:
        data = json.dumps(
            {
                "run_id": self.run_id,
                "seq": self.seq,
                "event_type": self.event_type,
                "timestamp": self.timestamp,
                "payload": self.payload,
            },
            default=str,
        )
        return f"id: {self.seq}\nevent: {self.event_type}\ndata: {data}\n\n"


class ExecutionEventBus:
    """Per-run event log supporting both replay (`after_seq`) and live async SSE streaming."""

    def __init__(self) -> None:
        self._history: dict[str, list[ExecutionEventMessage]] = defaultdict(list)
        self._subscribers: dict[str, list[asyncio.Queue[ExecutionEventMessage]]] = defaultdict(list)

    def publish(self, run_id: str, event_type: str, payload: dict[str, Any] | None = None) -> ExecutionEventMessage:
        hist = self._history[run_id]
        msg = ExecutionEventMessage(
            run_id=run_id,
            seq=len(hist) + 1,
            event_type=event_type,
            payload=dict(payload or {}),
            timestamp=datetime.now(UTC).isoformat(),
        )
        hist.append(msg)
        for queue in list(self._subscribers.get(run_id, ())):
            queue.put_nowait(msg)
        return msg

    def get_history(self, run_id: str, *, after_seq: int = 0) -> list[ExecutionEventMessage]:
        return [ev for ev in self._history.get(run_id, ()) if ev.seq > after_seq]

    async def subscribe(
        self,
        run_id: str,
        *,
        after_seq: int = 0,
        idle_timeout_seconds: float = 30.0,
    ) -> AsyncIterator[ExecutionEventMessage]:
        queue: asyncio.Queue[ExecutionEventMessage] = asyncio.Queue()
        self._subscribers[run_id].append(queue)
        try:
            # First replay any missed events in strict order
            last_seq = after_seq
            for ev in self.get_history(run_id, after_seq=after_seq):
                last_seq = ev.seq
                yield ev
                if ev.event_type in {"run.completed", "run.cancelled", "run.failed"}:
                    return

            # Then stream live events until terminal event or idle timeout
            while True:
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=idle_timeout_seconds)
                except asyncio.TimeoutError:
                    return
                if ev.seq <= last_seq:
                    continue
                last_seq = ev.seq
                yield ev
                if ev.event_type in {"run.completed", "run.cancelled", "run.failed"}:
                    return
        finally:
            subs = self._subscribers.get(run_id, [])
            if queue in subs:
                subs.remove(queue)
