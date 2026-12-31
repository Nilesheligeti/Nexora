"""Workflow graph validation (DAG cycle check, reachability, keys, agent refs)."""

from __future__ import annotations

import uuid
from collections import deque
from dataclasses import dataclass, field


@dataclass
class NodeInput:
    node_key: str
    node_type: str
    label: str
    agent_id: uuid.UUID | None = None


@dataclass
class EdgeInput:
    edge_key: str
    source_key: str
    target_key: str


@dataclass
class ValidationIssue:
    code: str
    message: str
    severity: str = "error"


@dataclass
class GraphValidationResult:
    valid: bool
    errors: list[ValidationIssue] = field(default_factory=list)
    warnings: list[ValidationIssue] = field(default_factory=list)
    node_count: int = 0
    edge_count: int = 0


def validate_workflow_graph(
    nodes: list[NodeInput],
    edges: list[EdgeInput],
    *,
    known_agent_ids: set[uuid.UUID] | None = None,
) -> GraphValidationResult:
    errors: list[ValidationIssue] = []
    warnings: list[ValidationIssue] = []

    if not nodes:
        errors.append(ValidationIssue("EMPTY_GRAPH", "Workflow must contain at least one node."))
        return GraphValidationResult(valid=False, errors=errors, warnings=warnings)

    node_keys: set[str] = set()
    start_keys: list[str] = []
    end_keys: list[str] = []

    for node in nodes:
        if node.node_key in node_keys:
            errors.append(ValidationIssue("DUPLICATE_NODE_KEY", f"Duplicate node key: '{node.node_key}'."))
        node_keys.add(node.node_key)
        if node.node_type == "start":
            start_keys.append(node.node_key)
        if node.node_type == "end":
            end_keys.append(node.node_key)
        if node.agent_id is not None and known_agent_ids is not None and node.agent_id not in known_agent_ids:
            errors.append(
                ValidationIssue(
                    "UNKNOWN_AGENT_REF",
                    f"Node '{node.node_key}' references unknown agent '{node.agent_id}'.",
                )
            )

    if len(start_keys) != 1:
        errors.append(
            ValidationIssue("INVALID_START_COUNT", f"Workflow must have exactly 1 start node (found {len(start_keys)}).")
        )
    if len(end_keys) == 0:
        warnings.append(ValidationIssue("NO_END_NODE", "Workflow has no explicit end node.", severity="warning"))

    edge_keys: set[str] = set()
    adjacency: dict[str, list[str]] = {k: [] for k in node_keys}
    indegree: dict[str, int] = {k: 0 for k in node_keys}

    for edge in edges:
        if edge.edge_key in edge_keys:
            errors.append(ValidationIssue("DUPLICATE_EDGE_KEY", f"Duplicate edge key: '{edge.edge_key}'."))
        edge_keys.add(edge.edge_key)
        if edge.source_key not in node_keys:
            errors.append(ValidationIssue("UNKNOWN_SOURCE_NODE", f"Edge '{edge.edge_key}' has unknown source '{edge.source_key}'."))
            continue
        if edge.target_key not in node_keys:
            errors.append(ValidationIssue("UNKNOWN_TARGET_NODE", f"Edge '{edge.edge_key}' has unknown target '{edge.target_key}'."))
            continue
        if edge.source_key == edge.target_key:
            errors.append(ValidationIssue("SELF_LOOP", f"Edge '{edge.edge_key}' creates a self-loop on '{edge.source_key}'."))
            continue
        adjacency[edge.source_key].append(edge.target_key)
        indegree[edge.target_key] += 1

    # Cycle detection via Kahn's topological sort
    queue = deque(k for k, deg in indegree.items() if deg == 0)
    visited = 0
    while queue:
        current = queue.popleft()
        visited += 1
        for nxt in adjacency.get(current, ()):
            indegree[nxt] -= 1
            if indegree[nxt] == 0:
                queue.append(nxt)
    if visited < len(node_keys):
        errors.append(ValidationIssue("CYCLE_DETECTED", "Workflow graph contains a cycle and is not a valid DAG."))

    # Reachability from start node
    if len(start_keys) == 1:
        reachable: set[str] = set()
        bfs = deque([start_keys[0]])
        while bfs:
            node_k = bfs.popleft()
            if node_k in reachable:
                continue
            reachable.add(node_k)
            for nxt in adjacency.get(node_k, ()):
                if nxt not in reachable:
                    bfs.append(nxt)
        unreachable = sorted(node_keys - reachable)
        if unreachable:
            warnings.append(
                ValidationIssue(
                    "UNREACHABLE_NODES",
                    f"Nodes not reachable from start: {', '.join(unreachable)}.",
                    severity="warning",
                )
            )

    return GraphValidationResult(
        valid=len(errors) == 0,
        errors=errors,
        warnings=warnings,
        node_count=len(nodes),
        edge_count=len(edges),
    )
