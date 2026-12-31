"""Agent configuration specs and loaders (dict/JSON/PostgreSQL)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class AgentConfigSpec(BaseModel):
    agent_id: str = Field(min_length=2, max_length=100)
    name: str = Field(min_length=2, max_length=160)
    description: str = ""
    role: str = "specialist"
    capabilities: list[str] = Field(default_factory=list)
    agent_type: str = "specialist"
    system_prompt: str = ""
    llm_provider: str | None = None
    model_alias: str = "balanced"
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    tool_permissions: list[str] = Field(default_factory=list)
    execution_status: str = "idle"
    timeout_seconds: float = Field(default=15.0, ge=0.05, le=300.0)
    max_retries: int = Field(default=2, ge=0, le=5)
    retry_backoff_seconds: float = Field(default=0.05, ge=0.0, le=10.0)
    fallback_agent_id: str | None = None
    requires_verification: bool = False
    enabled: bool = True
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentConfigLoader:
    """Loads validated AgentConfigSpec objects from dicts, JSON files, or PostgreSQL."""

    @staticmethod
    def from_dict(raw: dict[str, Any]) -> AgentConfigSpec:
        return AgentConfigSpec.model_validate(raw)

    @staticmethod
    def from_json_file(path: str | Path) -> list[AgentConfigSpec]:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        items = data if isinstance(data, list) else [data]
        return [AgentConfigSpec.model_validate(item) for item in items]

    @staticmethod
    def from_postgres(database_url: str, workspace_id: str) -> list[AgentConfigSpec]:
        """Load active dynamic agent definitions from `app.agents` + `app.agent_configurations`."""
        import psycopg

        clean_url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
        specs: list[AgentConfigSpec] = []
        with psycopg.connect(clean_url, connect_timeout=3) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT a.slug, a.name, a.description, a.agent_type,
                           c.system_prompt, c.temperature, c.grounding_enabled
                    FROM app.agents a
                    JOIN app.agent_configurations c ON c.agent_id = a.id
                    WHERE a.workspace_id = %s
                      AND a.deleted_at IS NULL
                      AND a.status = 'active'
                    """,
                    (workspace_id,),
                )
                for slug, name, desc, agent_type, prompt, temp, grounding in cur.fetchall():
                    specs.append(
                        AgentConfigSpec(
                            agent_id=str(slug),
                            name=str(name),
                            description=str(desc or ""),
                            agent_type=str(agent_type or "specialist"),
                            system_prompt=str(prompt or ""),
                            temperature=float(temp if temp is not None else 0.2),
                            requires_verification=bool(grounding),
                            capabilities=[str(agent_type), "dynamic"],
                        )
                    )
        return specs
