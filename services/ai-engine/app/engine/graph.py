"""Real LangGraph StateGraph supporting sequential, parallel, conditional, supervisor, hierarchical, and HITL flows."""

from __future__ import annotations

import asyncio
import time
from typing import Any

from langgraph.graph import END, StateGraph
from langgraph.types import Command, Send, interrupt

from app.engine.executor import AgentExecutor
from app.engine.intent import IntentClassifier
from app.engine.orchestration import CancellationRegistry, ExecutionEventBus
from app.engine.registry import AgentRegistry, build_default_registry
from app.engine.state import (
    AgentArtifact,
    ExecutionState,
    TaskSpec,
    TraceStep,
    create_initial_state,
)
from app.engine.supervisor import SupervisorAgent
from app.mcp import ApprovalStore, ToolRegistry


def build_orchestration_graph(
    *,
    registry: AgentRegistry | None = None,
    classifier: IntentClassifier | None = None,
    supervisor: SupervisorAgent | None = None,
    checkpointer=None,
    event_bus: ExecutionEventBus | None = None,
    cancellations: CancellationRegistry | None = None,
    tool_registry: ToolRegistry | None = None,
    approval_store: ApprovalStore | None = None,
    enable_hitl_interrupt: bool = True,
):
    """Compile the multi-agent LangGraph StateGraph with native HITL interrupts, parallel Send(), and tracing."""
    reg = registry or build_default_registry()
    intent_clf = classifier or IntentClassifier()
    sup = supervisor or SupervisorAgent(reg)
    executor = AgentExecutor(reg)
    bus = event_bus or ExecutionEventBus()
    cancel_reg = cancellations or CancellationRegistry()

    def _emit(run_id: str, event_type: str, payload: dict[str, Any] | None = None) -> None:
        if run_id:
            bus.publish(run_id, event_type, payload)

    async def _run_hierarchical_team(task: TaskSpec, shared_context: dict[str, Any]) -> dict[str, Any]:
        """Sub-supervisor delegating child specialist agents concurrently and rolling up a team artifact."""
        sub_agents: list[str] = list(task.payload.get("sub_agents") or [])
        team_name = str(task.payload.get("team_name") or "team")
        query = str(task.payload.get("query") or task.goal)

        valid_subs = [aid for aid in sub_agents if reg.has(aid)]
        child_tasks = [
            TaskSpec(
                task_id=f"{task.task_id}_sub_{i + 1}",
                agent_id=aid,
                goal=query,
                payload={"query": query},
            )
            for i, aid in enumerate(valid_subs)
        ]
        outcomes = await asyncio.gather(
            *(executor.execute(ct, shared_context) for ct in child_tasks)
        )
        sub_summaries = [
            f"[{o.artifact.agent_id}] {o.artifact.summary}"
            for o in outcomes
            if o.artifact is not None
        ]
        citations = [c for o in outcomes if o.artifact for c in o.artifact.citations]
        errors = [o.error.model_dump() for o in outcomes if o.error is not None]
        traces = [o.trace.model_dump() for o in outcomes]
        artifact = AgentArtifact(
            task_id=task.task_id,
            agent_id="hierarchical_lead",
            summary=f"Team '{team_name}' completed {len(sub_summaries)}/{len(child_tasks)} sub-task(s): "
            + " | ".join(sub_summaries),
            output={
                "team_name": team_name,
                "delegated_agents": valid_subs,
                "sub_artifact_count": len(sub_summaries),
                "error_count": len(errors),
            },
            citations=citations,
            confidence=0.9 if sub_summaries and not errors else 0.6,
        )
        return {
            "completed_task_ids": [task.task_id],
            "artifacts": [artifact.model_dump()],
            "errors": errors,
            "shared_context": {f"artifact:{task.task_id}": artifact.model_dump()},
            "trace_steps": [
                *traces,
                TraceStep(
                    node="hierarchical_lead",
                    agent_id="hierarchical_lead",
                    task_id=task.task_id,
                    status="completed" if sub_summaries else "failed",
                    detail=artifact.summary[:160],
                ).model_dump(),
            ],
        }

    async def safety_check_node(state: ExecutionState) -> dict[str, Any]:
        run_id = state.get("run_id", "")
        if cancel_reg.is_cancelled(run_id):
            _emit(run_id, "run.cancelled", {"stage": "safety_check"})
            return {"status": "CANCELLED", "route": "cancelled", "final_response": "Execution cancelled."}

        _emit(run_id, "node.started", {"node": "safety_check", "agent_id": "safety_agent"})
        if not reg.has("safety_agent"):
            return {"route": "classify_intent"}

        task = TaskSpec(
            task_id="safety_1",
            agent_id="safety_agent",
            goal="Screen incoming request for safety.",
            payload={"query": state.get("query", "")},
        )
        outcome = await executor.execute(task, dict(state.get("shared_context") or {}), allow_fallback=False)
        safe = bool(outcome.ok and outcome.artifact and outcome.artifact.output.get("safe", False))
        reason = (
            str(outcome.artifact.output.get("reason") or "")
            if outcome.ok and outcome.artifact
            else "Safety check failed; request blocked (fail-closed)."
        )
        _emit(
            run_id,
            "node.completed",
            {"node": "safety_check", "agent_id": "safety_agent", "safe": safe, "latency_ms": outcome.trace.latency_ms},
        )
        update: dict[str, Any] = {
            "trace_steps": [outcome.trace.model_dump()],
            "metadata": {"safety": outcome.artifact.output if outcome.artifact else {"safe": False}},
        }
        if not safe:
            msg = f"Request blocked by Safety Agent: {reason}"
            _emit(run_id, "run.completed", {"status": "COMPLETED", "blocked": True, "final_response": msg})
            update.update(
                {"status": "COMPLETED", "route": "blocked", "final_response": msg, "requires_verification": False}
            )
        else:
            update["route"] = "classify_intent"
        return update

    async def classify_intent_node(state: ExecutionState) -> dict[str, Any]:
        run_id = state.get("run_id", "")
        if cancel_reg.is_cancelled(run_id):
            _emit(run_id, "run.cancelled", {"stage": "classify_intent"})
            return {"status": "CANCELLED", "route": "cancelled", "final_response": "Execution cancelled."}

        _emit(run_id, "node.started", {"node": "classify_intent", "agent_id": "intent_agent"})
        if reg.has("intent_agent") and classifier is None:
            task = TaskSpec(
                task_id="intent_1",
                agent_id="intent_agent",
                goal="Classify user intent.",
                payload={"query": state.get("query", "")},
            )
            outcome = await executor.execute(task, dict(state.get("shared_context") or {}), allow_fallback=False)
            if outcome.ok and outcome.artifact is not None:
                out = outcome.artifact.output
                _emit(run_id, "node.completed", {"node": "classify_intent", "intent": out.get("intent")})
                return {
                    "intent": str(out.get("intent") or "general"),
                    "intent_confidence": float(out.get("confidence") or 0.6),
                    "intent_reason": str(out.get("reason") or ""),
                    "needs_parallel": bool(out.get("needs_parallel")),
                    "requires_verification": bool(out.get("requires_verification")),
                    "route": "clarify" if out.get("intent") == "clarify" else "supervisor",
                    "trace_steps": [outcome.trace.model_dump()],
                }

        started = time.perf_counter()
        result = await intent_clf.classify(state.get("query", ""))
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        _emit(run_id, "node.completed", {"node": "classify_intent", "intent": result.intent})
        return {
            "intent": result.intent,
            "intent_confidence": result.confidence,
            "intent_reason": result.reason,
            "needs_parallel": result.needs_parallel,
            "requires_verification": result.requires_verification,
            "route": "clarify" if result.intent == "clarify" else "supervisor",
            "trace_steps": [
                TraceStep(
                    node="classify_intent",
                    status="completed",
                    latency_ms=elapsed,
                    detail=f"intent={result.intent} ({result.confidence:.2f}): {result.reason}",
                ).model_dump()
            ],
        }

    async def supervisor_planner_node(state: ExecutionState) -> dict[str, Any]:
        run_id = state.get("run_id", "")
        if cancel_reg.is_cancelled(run_id):
            _emit(run_id, "run.cancelled", {"stage": "supervisor_planner"})
            return {"status": "CANCELLED", "route": "cancelled", "final_response": "Execution cancelled."}

        started = time.perf_counter()
        decision = await sup.plan_next(state)
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        _emit(
            run_id,
            "supervisor.plan",
            {
                "iteration": int(state.get("supervisor_iteration") or 0) + 1,
                "action": decision.action,
                "execution_mode": decision.execution_mode,
                "batch_agents": [t["agent_id"] for t in decision.batch],
                "reason": decision.reason,
            },
        )
        return {
            "plan": decision.plan,
            "active_batch": decision.batch,
            "supervisor_iteration": int(state.get("supervisor_iteration") or 0) + 1,
            "execution_mode": decision.execution_mode,
            "route": "dispatch" if decision.action == "dispatch" else "synthesizer",
            "trace_steps": [
                TraceStep(
                    node="supervisor_planner",
                    status="completed",
                    latency_ms=elapsed,
                    detail=decision.reason,
                ).model_dump()
            ],
        }

    async def execute_worker_node(state: ExecutionState) -> dict[str, Any]:
        run_id = state.get("run_id", "")
        raw_task = state.get("current_task") or {}
        task = TaskSpec.model_validate(raw_task)
        ctx = dict(state.get("shared_context") or {})

        if cancel_reg.is_cancelled(run_id):
            _emit(run_id, "run.cancelled", {"stage": task.agent_id})
            return {"completed_task_ids": [task.task_id], "status": "CANCELLED"}

        if task.agent_id == "hierarchical_lead":
            _emit(run_id, "node.started", {"node": "hierarchical_lead", "task_id": task.task_id})
            result = await _run_hierarchical_team(task, ctx)
            _emit(run_id, "node.completed", {"node": "hierarchical_lead", "task_id": task.task_id})
            return result

        # Approval-gated MCP / built-in tool invocation (NEVER executes before approval!)
        if task.agent_id == "tool_executor" and tool_registry is not None:
            tool_name = str(task.payload.get("tool_name") or "")
            arguments = dict(task.payload.get("arguments") or {})
            allowed_tools = task.payload.get("allowed_tools")
            ttl_s = float(task.payload.get("approval_ttl_seconds") or 3600.0)
            defn = tool_registry.get_definition(tool_name)
            approved = False
            decision_status = "not_required"
            reason = ""

            if defn is not None and tool_registry.is_allowed(tool_name, allowed_tools) and tool_registry.requires_approval(tool_name):
                apr_id = None
                if approval_store is not None:
                    rec = approval_store.create(
                        run_id=run_id,
                        workspace_id=str(state.get("workspace_id") or "default"),
                        requested_for_user=str(state.get("user_id") or "anonymous"),
                        tool_name=tool_name,
                        risk_level=defn.risk_level,
                        summary=f"Approve tool '{tool_name}' ({defn.risk_level} risk)",
                        arguments_preview=arguments,
                        ttl_seconds=ttl_s,
                    )
                    apr_id = rec.approval_id
                int_payload = {
                    "kind": "mcp_tool_approval",
                    "approval_id": apr_id,
                    "tool_name": tool_name,
                    "risk_level": defn.risk_level,
                    "summary": f"Approve tool '{tool_name}' ({defn.risk_level} risk)",
                    "arguments_preview": arguments,
                    "task_id": task.task_id,
                }
                _emit(run_id, "hitl.required", int_payload)
                resume_val = interrupt(int_payload)
                action = str((resume_val or {}).get("action", "reject")).strip().lower()
                reason = str((resume_val or {}).get("reason", ""))
                if action in {"approve", "approved"}:
                    approved = True
                    decision_status = "approved"
                elif action == "expired":
                    decision_status = "expired"
                else:
                    decision_status = "rejected"
                _emit(
                    run_id,
                    "hitl.resumed",
                    {"approval_id": apr_id, "tool_name": tool_name, "status": decision_status, "reason": reason},
                )

            if decision_status in {"rejected", "expired"}:
                summary = f"Tool '{tool_name}' blocked ({decision_status}): {reason or 'not approved'}."
                art = AgentArtifact(
                    task_id=task.task_id,
                    agent_id="tool_executor",
                    summary=summary,
                    output={"tool_name": tool_name, "ok": False, "blocked_reason": decision_status},
                    confidence=1.0,
                )
                return {
                    "completed_task_ids": [task.task_id],
                    "artifacts": [art.model_dump()],
                    "trace_steps": [
                        TraceStep(
                            node="execute_worker",
                            agent_id="tool_executor",
                            task_id=task.task_id,
                            status="skipped",
                            detail=summary,
                        ).model_dump()
                    ],
                }

            tool_res = await tool_registry.execute(
                tool_name,
                arguments,
                context={**ctx, "workspace_id": state.get("workspace_id", "default"), "user_id": state.get("user_id", "anonymous")},
                allowed_tools=allowed_tools,
                approved=approved,
            )
            art = AgentArtifact(
                task_id=task.task_id,
                agent_id="tool_executor",
                summary=(
                    f"Tool '{tool_name}' succeeded: {str(tool_res.output)[:180]}"
                    if tool_res.ok
                    else f"Tool '{tool_name}' failed: {tool_res.error}"
                ),
                output=tool_res.model_dump(),
                confidence=1.0 if tool_res.ok else 0.3,
                latency_ms=tool_res.latency_ms,
            )
            return {
                "completed_task_ids": [task.task_id],
                "artifacts": [art.model_dump()],
                "shared_context": {f"artifact:{task.task_id}": art.model_dump()},
                "trace_steps": [
                    TraceStep(
                        node="execute_worker",
                        agent_id="tool_executor",
                        task_id=task.task_id,
                        status="completed" if tool_res.ok else "failed",
                        latency_ms=tool_res.latency_ms,
                        detail=art.summary[:160],
                    ).model_dump()
                ],
            }

        _emit(run_id, "node.started", {"node": "execute_worker", "agent_id": task.agent_id, "task_id": task.task_id})
        outcome = await executor.execute(task, ctx)

        # Native LangGraph HITL interrupt when human_approval_agent returns status="pending"
        if (
            enable_hitl_interrupt
            and task.agent_id == "human_approval_agent"
            and outcome.artifact is not None
            and outcome.artifact.output.get("status") == "pending"
        ):
            payload = {
                "kind": outcome.artifact.output.get("kind", "web_search_approval"),
                "risk_level": outcome.artifact.output.get("risk_level", "medium"),
                "summary": outcome.artifact.output.get("summary", ""),
                "query": state.get("query", ""),
                "task_id": task.task_id,
            }
            _emit(run_id, "hitl.required", payload)
            resume_val = interrupt(payload)
            action = str((resume_val or {}).get("action", "reject")).strip().lower()
            reason = str((resume_val or {}).get("reason", ""))
            approved = action in {"approve", "approved"}
            _emit(run_id, "hitl.resumed", {"action": action, "approved": approved, "reason": reason})

            updated_output = {
                **outcome.artifact.output,
                "status": "approved" if approved else "rejected",
                "reason": reason,
            }
            outcome.artifact.output = updated_output
            outcome.artifact.summary = (
                f"Human approval {'approved' if approved else 'rejected'}: {reason or payload['summary']}"
            )
            outcome.context_update = {
                **(outcome.context_update or {}),
                f"artifact:{task.task_id}": outcome.artifact.model_dump(),
                "approval_decision": "approved" if approved else "rejected",
            }
            outcome.trace.detail = outcome.artifact.summary[:160]

        if outcome.trace.status == "recovered":
            _emit(
                run_id,
                "worker.recovered",
                {"agent_id": task.agent_id, "task_id": task.task_id, "detail": outcome.trace.detail},
            )
        elif outcome.trace.attempts > 1:
            _emit(
                run_id,
                "worker.retry",
                {"agent_id": task.agent_id, "task_id": task.task_id, "attempts": outcome.trace.attempts},
            )
        _emit(
            run_id,
            "node.completed",
            {
                "node": "execute_worker",
                "agent_id": task.agent_id,
                "task_id": task.task_id,
                "status": outcome.trace.status,
                "latency_ms": outcome.trace.latency_ms,
                "attempts": outcome.trace.attempts,
            },
        )

        update: dict[str, Any] = {
            "completed_task_ids": [task.task_id],
            "trace_steps": [outcome.trace.model_dump()],
        }
        if outcome.artifact is not None:
            update["artifacts"] = [outcome.artifact.model_dump()]
        if outcome.context_update:
            update["shared_context"] = outcome.context_update
        if outcome.error is not None:
            update["errors"] = [outcome.error.model_dump()]
        return update

    async def synthesizer_node(state: ExecutionState) -> dict[str, Any]:
        run_id = state.get("run_id", "")
        if cancel_reg.is_cancelled(run_id):
            _emit(run_id, "run.cancelled", {"stage": "synthesizer"})
            return {"status": "CANCELLED", "final_response": "Execution cancelled.", "requires_verification": False}

        artifacts = list(state.get("artifacts") or [])
        errors = list(state.get("errors") or [])
        _emit(run_id, "node.started", {"node": "synthesizer", "agent_id": "response_generation_agent"})

        if reg.has("response_generation_agent"):
            task = TaskSpec(
                task_id="response_1",
                agent_id="response_generation_agent",
                goal="Generate grounded final response.",
                payload={"query": state.get("query", ""), "artifacts": artifacts, "errors": errors},
            )
            outcome = await executor.execute(task, dict(state.get("shared_context") or {}), allow_fallback=False)
            if outcome.ok and outcome.artifact is not None:
                _emit(run_id, "node.completed", {"node": "synthesizer", "latency_ms": outcome.trace.latency_ms})
                final_status = "VERIFYING" if state.get("requires_verification") else "COMPLETED"
                if final_status == "COMPLETED":
                    _emit(run_id, "run.completed", {"status": "COMPLETED", "final_response": outcome.artifact.summary})
                return {
                    "final_response": outcome.artifact.summary,
                    "status": final_status,
                    "trace_steps": [outcome.trace.model_dump()],
                    "metadata": {"response_meta": outcome.artifact.output},
                }

        started = time.perf_counter()
        final_text = (
            "\n".join(f"- [{a['agent_id']}] {a['summary']}" for a in artifacts)
            if artifacts
            else "No agent output was produced."
        )
        elapsed = round((time.perf_counter() - started) * 1000, 2)
        final_status = "VERIFYING" if state.get("requires_verification") else "COMPLETED"
        if final_status == "COMPLETED":
            _emit(run_id, "run.completed", {"status": "COMPLETED", "final_response": final_text})
        return {
            "final_response": final_text,
            "status": final_status,
            "trace_steps": [
                TraceStep(node="synthesizer", status="completed" if artifacts else "failed", latency_ms=elapsed).model_dump()
            ],
        }

    async def verify_node(state: ExecutionState) -> dict[str, Any]:
        run_id = state.get("run_id", "")
        if not reg.has("evaluation_agent"):
            _emit(run_id, "run.completed", {"status": "COMPLETED", "final_response": state.get("final_response", "")})
            return {"status": "COMPLETED"}

        _emit(run_id, "node.started", {"node": "verify", "agent_id": "evaluation_agent"})
        task = TaskSpec(
            task_id="eval_1",
            agent_id="evaluation_agent",
            goal="Evaluate final response quality.",
            payload={
                "final_response": state.get("final_response", ""),
                "artifacts": list(state.get("artifacts") or []),
                "errors": list(state.get("errors") or []),
            },
        )
        outcome = await executor.execute(task, dict(state.get("shared_context") or {}), allow_fallback=False)
        report = outcome.artifact.output if outcome.artifact is not None else {"passed": False}
        final_status = "COMPLETED" if outcome.ok else "FAILED"
        _emit(
            run_id,
            "run.completed",
            {
                "status": final_status,
                "score": report.get("score"),
                "final_response": state.get("final_response", ""),
            },
        )
        return {
            "verification_report": report,
            "status": final_status,
            "trace_steps": [outcome.trace.model_dump()],
        }

    def _route_after_safety(state: ExecutionState) -> str:
        return END if state.get("route") in {"blocked", "cancelled"} else "classify_intent"

    def _route_after_intent(state: ExecutionState) -> str:
        return END if state.get("route") == "cancelled" else "supervisor_planner"

    def _route_after_supervisor(state: ExecutionState):
        if state.get("route") == "cancelled":
            return END
        batch = list(state.get("active_batch") or [])
        if state.get("route") == "dispatch" and batch:
            return [
                Send(
                    "execute_worker",
                    {
                        "run_id": state.get("run_id", ""),
                        "workspace_id": state.get("workspace_id", "default"),
                        "user_id": state.get("user_id", "anonymous"),
                        "query": state.get("query", ""),
                        "current_task": task,
                        "shared_context": dict(state.get("shared_context") or {}),
                    },
                )
                for task in batch
            ]
        return "synthesizer"

    def _route_after_synthesis(state: ExecutionState) -> str:
        if state.get("status") == "CANCELLED":
            return END
        if state.get("requires_verification") and reg.has("evaluation_agent"):
            return "verify"
        return END

    graph = StateGraph(ExecutionState)
    graph.add_node("safety_check", safety_check_node)
    graph.add_node("classify_intent", classify_intent_node)
    graph.add_node("supervisor_planner", supervisor_planner_node)
    graph.add_node("execute_worker", execute_worker_node)
    graph.add_node("synthesizer", synthesizer_node)
    graph.add_node("verify", verify_node)

    graph.set_entry_point("safety_check")
    graph.add_conditional_edges("safety_check", _route_after_safety, ["classify_intent", END])
    graph.add_conditional_edges("classify_intent", _route_after_intent, ["supervisor_planner", END])
    graph.add_conditional_edges("supervisor_planner", _route_after_supervisor, ["execute_worker", "synthesizer", END])
    graph.add_edge("execute_worker", "supervisor_planner")
    graph.add_conditional_edges("synthesizer", _route_after_synthesis, ["verify", END])
    graph.add_edge("verify", END)

    return graph.compile(checkpointer=checkpointer)


class ExecutionEngine:
    """High-level runtime facade supporting invoke, HITL resume, cancellation, checkpoints, and SSE events."""

    def __init__(
        self,
        *,
        registry: AgentRegistry | None = None,
        classifier: IntentClassifier | None = None,
        supervisor: SupervisorAgent | None = None,
        checkpointer=None,
        event_bus: ExecutionEventBus | None = None,
        cancellations: CancellationRegistry | None = None,
        tool_registry: ToolRegistry | None = None,
        approval_store: ApprovalStore | None = None,
        enable_hitl_interrupt: bool = True,
    ) -> None:
        self.registry = registry or build_default_registry()
        self.classifier = classifier
        self.supervisor = supervisor or SupervisorAgent(self.registry)
        self.checkpointer = checkpointer
        self.event_bus = event_bus or ExecutionEventBus()
        self.cancellations = cancellations or CancellationRegistry()
        self.tool_registry = tool_registry
        self.approval_store = approval_store
        self.enable_hitl_interrupt = enable_hitl_interrupt
        self.graph = build_orchestration_graph(
            registry=self.registry,
            classifier=classifier,
            supervisor=self.supervisor,
            checkpointer=checkpointer,
            event_bus=self.event_bus,
            cancellations=self.cancellations,
            tool_registry=tool_registry,
            approval_store=approval_store,
            enable_hitl_interrupt=enable_hitl_interrupt,
        )

    def _normalize_result(self, raw: dict[str, Any]) -> dict[str, Any]:
        result = dict(raw)
        interrupts = result.get("__interrupt__")
        if interrupts:
            first = interrupts[0]
            payload = getattr(first, "value", first)
            result["status"] = "WAITING_HITL"
            result["interrupt_payload"] = payload
        return result

    async def invoke(
        self,
        *,
        run_id: str,
        query: str,
        workspace_id: str = "default",
        user_id: str = "anonymous",
        thread_id: str | None = None,
        pinned_agent_id: str | None = None,
        shared_context: dict[str, Any] | None = None,
        max_iterations: int = 8,
    ) -> dict[str, Any]:
        self.cancellations.clear(run_id)
        self.event_bus.publish(run_id, "run.status", {"status": "RUNNING", "query": query[:200]})
        initial = create_initial_state(
            run_id=run_id,
            query=query,
            workspace_id=workspace_id,
            user_id=user_id,
            thread_id=thread_id,
            pinned_agent_id=pinned_agent_id,
            shared_context=shared_context,
            max_iterations=max_iterations,
        )
        config = {"configurable": {"thread_id": thread_id or run_id}}
        raw = await self.graph.ainvoke(initial, config=config)
        return self._normalize_result(raw)

    async def resume(self, *, run_id: str, decision: dict[str, Any], thread_id: str | None = None) -> dict[str, Any]:
        config = {"configurable": {"thread_id": thread_id or run_id}}
        raw = await self.graph.ainvoke(Command(resume=decision), config=config)
        return self._normalize_result(raw)

    def cancel(self, run_id: str) -> None:
        self.cancellations.cancel(run_id)
        self.event_bus.publish(run_id, "run.cancelled", {"requested": True})

    async def get_checkpoint_state(self, thread_id: str) -> dict[str, Any] | None:
        if self.checkpointer is None:
            return None
        config = {"configurable": {"thread_id": thread_id}}
        snapshot = await self.graph.aget_state(config)
        if snapshot is None or not snapshot.values:
            return None
        return {
            "thread_id": thread_id,
            "values": dict(snapshot.values),
            "next": list(snapshot.next),
            "checkpoint_id": (snapshot.config or {}).get("configurable", {}).get("checkpoint_id"),
        }
