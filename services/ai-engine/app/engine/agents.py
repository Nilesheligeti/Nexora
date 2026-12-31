"""Built-in specialist agents — re-exports the 12 independent AI workers plus compatibility aliases."""

from __future__ import annotations

from typing import Any

from app.engine.config_loader import AgentConfigSpec
from app.engine.executor import BaseAgent
from app.engine.specialized_agents import (
    ClarificationAgent,
    EvaluationAgent,
    HumanApprovalAgent,
    IntentClassificationAgent,
    KnowledgeGraphAgent,
    MathAgent,
    QueryRewritingAgent,
    RAGAgent,
    RecencyGuardAgent,
    ResponseGenerationAgent,
    SafetyAgent,
    WebResearchAgent,
    evaluate_math_query,
)
from app.engine.state import AgentArtifact, TaskSpec

# Backward-compatible aliases for earlier engine modules/tests
ResearchAgent = RAGAgent
VerificationAgent = EvaluationAgent


class AnalysisAgent(BaseAgent):
    spec = AgentConfigSpec(
        agent_id="analysis_agent",
        name="Analytical Synthesis Agent",
        description="Combines retrieved evidence and quantitative findings into structured insights.",
        role="analyst",
        capabilities=["analysis", "comparison", "reasoning"],
        system_prompt="Combine upstream specialist artifacts into structured analytical insights.",
        model_alias="balanced",
        timeout_seconds=10.0,
        max_retries=1,
        fallback_agent_id="general_agent",
        requires_verification=True,
    )

    async def run(self, task: TaskSpec, shared_context: dict[str, Any]) -> AgentArtifact:
        upstream = [
            v for k, v in shared_context.items() if k.startswith("artifact:") and isinstance(v, dict)
        ]
        highlights = [str(item.get("summary") or "") for item in upstream if item.get("summary")]
        summary = (
            f"Analyzed {len(highlights)} upstream artifact(s) for '{task.goal}': " + " | ".join(highlights)
            if highlights
            else f"Structured analysis frame prepared for '{task.goal}'."
        )
        return AgentArtifact(
            task_id=task.task_id,
            agent_id=self.spec.agent_id,
            summary=summary,
            output={"input_artifact_count": len(upstream), "highlights": highlights},
            confidence=0.86 if highlights else 0.65,
        )


class GeneralAgent(BaseAgent):
    spec = AgentConfigSpec(
        agent_id="general_agent",
        name="General Assistant Agent",
        description="Handles greetings, general prompts, and graceful fallbacks.",
        role="generalist",
        capabilities=["general", "chat", "fallback"],
        system_prompt="Respond helpfully and concisely to general requests and fallback recoveries.",
        model_alias="fast",
        timeout_seconds=5.0,
        max_retries=0,
        requires_verification=False,
    )

    async def run(self, task: TaskSpec, shared_context: dict[str, Any]) -> AgentArtifact:
        query = str(task.payload.get("query") or task.goal).strip()
        if query.lower().startswith(("hi", "hello", "hey")):
            summary = "Hello! I am AgentForge. Tell me what you want to research, calculate, or analyze."
        elif "recovered_from" in task.payload:
            err = task.payload["recovered_from"]
            summary = (
                f"Recovered cleanly after {err.get('agent_id', 'specialist')} failed "
                f"({err.get('error_type', 'error')})."
            )
        else:
            summary = f"Received request: '{query}'. Ask about your documents, web research, or calculations."
        return AgentArtifact(
            task_id=task.task_id,
            agent_id=self.spec.agent_id,
            summary=summary,
            output={"query": query},
            confidence=0.75,
        )


__all__ = [
    "AnalysisAgent",
    "ClarificationAgent",
    "EvaluationAgent",
    "GeneralAgent",
    "HumanApprovalAgent",
    "IntentClassificationAgent",
    "KnowledgeGraphAgent",
    "MathAgent",
    "QueryRewritingAgent",
    "RAGAgent",
    "RecencyGuardAgent",
    "ResearchAgent",
    "ResponseGenerationAgent",
    "SafetyAgent",
    "VerificationAgent",
    "WebResearchAgent",
    "evaluate_math_query",
]
