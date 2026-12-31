"""Dynamic SupervisorAgent choosing sequential, parallel, conditional, or hierarchical execution."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from app.engine.registry import AgentRegistry
from app.engine.state import ExecutionState, TaskSpec


@dataclass(frozen=True)
class SupervisorDecision:
    action: str  # dispatch | synthesize | hitl_interrupt
    plan: list[dict[str, Any]]
    batch: list[dict[str, Any]]
    execution_mode: str
    reason: str


class SupervisorAgent:
    """Chooses which registered agents run, dynamically deciding sequential vs. parallel vs. hierarchical."""

    def __init__(
        self,
        registry: AgentRegistry,
        llm_planner: Callable[[ExecutionState, list[dict[str, object]]], Awaitable[list[TaskSpec] | None]] | None = None,
    ) -> None:
        self.registry = registry
        self.llm_planner = llm_planner

    async def plan_next(self, state: ExecutionState) -> SupervisorDecision:
        existing_plan = list(state.get("plan") or [])
        completed = set(state.get("completed_task_ids") or [])
        iteration = int(state.get("supervisor_iteration") or 0)
        max_iterations = int(state.get("max_iterations") or 8)

        if iteration >= max_iterations:
            return SupervisorDecision(
                action="synthesize",
                plan=existing_plan,
                batch=[],
                execution_mode=str(state.get("execution_mode") or "hybrid"),
                reason=f"Reached max supervisor iterations ({max_iterations}); finalizing.",
            )

        if not existing_plan:
            specs = self.registry.describe_for_supervisor()
            if self.llm_planner is not None:
                llm_tasks = await self.llm_planner(state, specs)
                if llm_tasks:
                    _builtin_executors = {"tool_executor", "hierarchical_lead"}
                    existing_plan = [
                        t.model_dump()
                        for t in llm_tasks
                        if self.registry.has(t.agent_id) or t.agent_id in _builtin_executors
                    ]
            if not existing_plan:
                existing_plan = self._build_dynamic_plan(state)

        ready: list[dict[str, Any]] = []
        for raw_task in existing_plan:
            task_id = str(raw_task["task_id"])
            if task_id in completed:
                continue
            deps = set(raw_task.get("depends_on") or [])
            if deps.issubset(completed):
                ready.append(raw_task)

        if not ready:
            return SupervisorDecision(
                action="synthesize",
                plan=existing_plan,
                batch=[],
                execution_mode=str(state.get("execution_mode") or "hybrid"),
                reason="All planned tasks completed; proceeding to response generation.",
            )

        mode = "parallel" if len(ready) > 1 else ("sequential" if completed else "direct")
        if completed and len(ready) > 1:
            mode = "hybrid"
        if any(t.get("payload", {}).get("hierarchical") for t in ready):
            mode = "hierarchical"

        return SupervisorDecision(
            action="dispatch",
            plan=existing_plan,
            batch=ready,
            execution_mode=mode,
            reason=f"Dispatching {len(ready)} ready task(s) ({mode}): {[t['agent_id'] for t in ready]}",
        )

    def _build_dynamic_plan(self, state: ExecutionState) -> list[dict[str, Any]]:
        query = state.get("query", "")
        intent = state.get("intent", "general")
        pinned = state.get("pinned_agent_id")
        ctx = state.get("shared_context") or {}
        has_docs = bool(ctx.get("documents"))

        if pinned and self.registry.has(pinned):
            return [
                TaskSpec(task_id="pinned_1", agent_id=pinned, goal=query, payload={"query": query}).model_dump()
            ]

        if intent == "clarify" and self.registry.has("clarification_agent"):
            return [
                TaskSpec(
                    task_id="clarify_1",
                    agent_id="clarification_agent",
                    goal=query,
                    payload={"query": query},
                ).model_dump()
            ]

        # Hierarchical multi-agent delegation when sub-teams are supplied or explicitly requested
        if ctx.get("hierarchical_teams"):
            teams: list[dict[str, Any]] = list(ctx["hierarchical_teams"])
            return [
                TaskSpec(
                    task_id=f"team_{idx + 1}",
                    agent_id="hierarchical_lead",
                    goal=str(team.get("goal") or query),
                    payload={
                        "query": str(team.get("query") or query),
                        "team_name": str(team.get("name") or f"team-{idx + 1}"),
                        "sub_agents": list(team.get("agents") or []),
                        "hierarchical": True,
                    },
                ).model_dump()
                for idx, team in enumerate(teams)
            ]

        tasks: list[TaskSpec] = []
        base_deps: list[str] = []
        if ctx.get("history") and self.registry.has("query_rewriter_agent"):
            tasks.append(
                TaskSpec(
                    task_id="rewrite_1",
                    agent_id="query_rewriter_agent",
                    goal=query,
                    payload={"query": query, "history": ctx.get("history")},
                )
            )
            base_deps = ["rewrite_1"]

        # Dynamic parallel research fan-out: web + RAG + KG run in parallel when documents exist!
        if intent == "web_research":
            prev = list(base_deps)
            if self.registry.has("recency_guard_agent"):
                tasks.append(
                    TaskSpec(
                        task_id="recency_1",
                        agent_id="recency_guard_agent",
                        goal=query,
                        depends_on=prev,
                        payload={"query": query},
                    )
                )
                prev = ["recency_1"]
            if self.registry.has("human_approval_agent") and ctx.get("require_web_approval", True):
                tasks.append(
                    TaskSpec(
                        task_id="approval_1",
                        agent_id="human_approval_agent",
                        goal=query,
                        depends_on=prev,
                        payload={"query": query, "action_type": "web_search_approval", "risk_level": "medium"},
                    )
                )
                prev = ["approval_1"]
            if self.registry.has("web_research_agent"):
                tasks.append(
                    TaskSpec(
                        task_id="web_1",
                        agent_id="web_research_agent",
                        goal=query,
                        depends_on=prev,
                        payload={"query": query},
                        fallback_agent_id="general_agent",
                    )
                )
            # Dynamically include RAG + KG in parallel with Web Research when workspace docs exist!
            if has_docs:
                if self.registry.has("rag_agent"):
                    tasks.append(
                        TaskSpec(
                            task_id="rag_1",
                            agent_id="rag_agent",
                            goal=query,
                            depends_on=prev,
                            payload={"query": query},
                            fallback_agent_id="general_agent",
                        )
                    )
                if self.registry.has("knowledge_graph_agent"):
                    tasks.append(
                        TaskSpec(
                            task_id="kg_1",
                            agent_id="knowledge_graph_agent",
                            goal=query,
                            depends_on=prev,
                            payload={"query": query},
                        )
                    )
            return [t.model_dump() for t in tasks]

        if intent == "kg":
            wave1: list[str] = []
            if self.registry.has("knowledge_graph_agent"):
                tasks.append(
                    TaskSpec(task_id="kg_1", agent_id="knowledge_graph_agent", goal=query, depends_on=base_deps, payload={"query": query})
                )
                wave1.append("kg_1")
            if self.registry.has("rag_agent"):
                tasks.append(
                    TaskSpec(task_id="rag_1", agent_id="rag_agent", goal=query, depends_on=base_deps, payload={"query": query})
                )
                wave1.append("rag_1")
            if self.registry.has("analysis_agent") and wave1:
                tasks.append(
                    TaskSpec(task_id="analysis_1", agent_id="analysis_agent", goal=query, depends_on=wave1, payload={"query": query})
                )
            return [t.model_dump() for t in tasks]

        if intent == "multi_step":
            wave1_ids: list[str] = []
            lower = query.lower()
            if self.registry.has("rag_agent"):
                tasks.append(
                    TaskSpec(
                        task_id="rag_1",
                        agent_id="rag_agent",
                        goal=f"Gather evidence for: {query}",
                        depends_on=base_deps,
                        payload={"query": query},
                        fallback_agent_id="general_agent",
                    )
                )
                wave1_ids.append("rag_1")
            has_math_signal = any(ch.isdigit() for ch in query) and any(
                kw in lower for kw in ("+", "-", "*", "/", "%", "percent", "calculate", "compute")
            )
            if has_math_signal and self.registry.has("math_agent"):
                tasks.append(
                    TaskSpec(
                        task_id="math_1",
                        agent_id="math_agent",
                        goal=f"Compute exact math in: {query}",
                        depends_on=base_deps,
                        payload={"query": query},
                    )
                )
                wave1_ids.append("math_1")
            if has_docs and self.registry.has("knowledge_graph_agent") and any(
                kw in lower for kw in ("relation", "connect", "depend", "graph", "architecture", "policy")
            ):
                tasks.append(
                    TaskSpec(
                        task_id="kg_1",
                        agent_id="knowledge_graph_agent",
                        goal=f"Extract relationships for: {query}",
                        depends_on=base_deps,
                        payload={"query": query},
                    )
                )
                wave1_ids.append("kg_1")
            if self.registry.has("analysis_agent"):
                tasks.append(
                    TaskSpec(
                        task_id="analysis_1",
                        agent_id="analysis_agent",
                        goal=f"Synthesize findings for: {query}",
                        depends_on=wave1_ids or base_deps,
                        payload={"query": query},
                        fallback_agent_id="general_agent",
                    )
                )
            return [t.model_dump() for t in tasks]

        if intent == "math" and self.registry.has("math_agent"):
            tasks.append(TaskSpec(task_id="math_1", agent_id="math_agent", goal=query, depends_on=base_deps, payload={"query": query}))
            return [t.model_dump() for t in tasks]

        if intent in {"rag", "research"} and self.registry.has("rag_agent"):
            tasks.append(
                TaskSpec(
                    task_id="rag_1",
                    agent_id="rag_agent",
                    goal=query,
                    depends_on=base_deps,
                    payload={"query": query},
                    fallback_agent_id="general_agent",
                )
            )
            return [t.model_dump() for t in tasks]

        if intent == "analysis":
            deps = list(base_deps)
            if self.registry.has("rag_agent"):
                tasks.append(
                    TaskSpec(
                        task_id="rag_1",
                        agent_id="rag_agent",
                        goal=f"Retrieve background evidence for: {query}",
                        depends_on=base_deps,
                        payload={"query": query},
                        fallback_agent_id="general_agent",
                    )
                )
                deps = ["rag_1"]
            if self.registry.has("analysis_agent"):
                tasks.append(
                    TaskSpec(
                        task_id="analysis_1",
                        agent_id="analysis_agent",
                        goal=query,
                        depends_on=deps,
                        payload={"query": query},
                        fallback_agent_id="general_agent",
                    )
                )
            return [t.model_dump() for t in tasks]

        tasks.append(
            TaskSpec(task_id="general_1", agent_id="general_agent", goal=query, depends_on=base_deps, payload={"query": query})
        )
        return [t.model_dump() for t in tasks]
