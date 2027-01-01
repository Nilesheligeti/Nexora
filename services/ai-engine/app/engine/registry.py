"""Agent registry enabling dynamic discovery, lookup, and supervisor planning."""

from __future__ import annotations

from app.engine.config_loader import AgentConfigSpec
from app.engine.executor import BaseAgent
from app.llm import UnifiedLLMGateway


class AgentRegistry:
    """Registry of independently executable agents and their runtime specs."""

    def __init__(self) -> None:
        self._agents: dict[str, BaseAgent] = {}

    def register(self, agent: BaseAgent, *, replace: bool = True) -> None:
        agent_id = agent.spec.agent_id
        if not replace and agent_id in self._agents:
            raise ValueError(f"Agent '{agent_id}' is already registered.")
        self._agents[agent_id] = agent

    def unregister(self, agent_id: str) -> None:
        self._agents.pop(agent_id, None)

    def get(self, agent_id: str) -> BaseAgent | None:
        agent = self._agents.get(agent_id)
        if agent is not None and not agent.spec.enabled:
            return None
        return agent

    def has(self, agent_id: str) -> bool:
        return self.get(agent_id) is not None

    def list_specs(self, *, enabled_only: bool = True) -> list[AgentConfigSpec]:
        specs = [agent.spec for agent in self._agents.values()]
        if enabled_only:
            specs = [s for s in specs if s.enabled]
        return sorted(specs, key=lambda s: s.agent_id)

    def find_by_capability(self, capability: str) -> list[BaseAgent]:
        cap = capability.strip().lower()
        return [
            agent
            for agent in self._agents.values()
            if agent.spec.enabled and any(c.lower() == cap for c in agent.spec.capabilities)
        ]

    def describe_for_supervisor(self) -> list[dict[str, object]]:
        return [
            {
                "agent_id": spec.agent_id,
                "name": spec.name,
                "role": spec.role,
                "description": spec.description,
                "capabilities": spec.capabilities,
                "tool_permissions": spec.tool_permissions,
                "fallback_agent_id": spec.fallback_agent_id,
            }
            for spec in self.list_specs(enabled_only=True)
        ]


def build_default_registry(
    llm_gateway: UnifiedLLMGateway | None = None,
    *,
    web_search_fn=None,
    enable_public_web: bool = False,
) -> AgentRegistry:
    """Create a registry pre-populated with all 12 specialized agents + helpers."""
    from app.engine.agents import (
        AnalysisAgent,
        ClarificationAgent,
        EvaluationAgent,
        GeneralAgent,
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
    )

    registry = AgentRegistry()
    # 12 core specialized AI workers
    registry.register(SafetyAgent(llm_gateway=llm_gateway))
    registry.register(IntentClassificationAgent(llm_gateway=llm_gateway))
    registry.register(ClarificationAgent(llm_gateway=llm_gateway))
    registry.register(QueryRewritingAgent(llm_gateway=llm_gateway))
    registry.register(RecencyGuardAgent())
    registry.register(HumanApprovalAgent())
    registry.register(WebResearchAgent(search_fn=web_search_fn, enable_public_fallback=enable_public_web))
    registry.register(KnowledgeGraphAgent())
    registry.register(RAGAgent())
    registry.register(MathAgent())
    registry.register(ResponseGenerationAgent(llm_gateway=llm_gateway))
    registry.register(EvaluationAgent(llm_gateway=llm_gateway))
    # Additional orchestration helpers
    registry.register(AnalysisAgent())
    registry.register(GeneralAgent())
    return registry
