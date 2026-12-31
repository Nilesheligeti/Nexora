"""Pydantic v2 validation schemas for AgentForge persistent entities and pagination."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, field_validator

T = TypeVar("T")

_SLUG_PATTERN = r"^[a-z0-9][a-z0-9_-]{1,98}[a-z0-9]$"


class PageParams(BaseModel):
    limit: int = Field(default=50, ge=1, le=200)
    offset: int = Field(default=0, ge=0)


class PageResult(BaseModel, Generic[T]):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    items: list[T]
    total: int
    limit: int
    offset: int

    @property
    def has_more(self) -> bool:
        return (self.offset + len(self.items)) < self.total


class WorkspaceCreate(BaseModel):
    slug: str = Field(pattern=_SLUG_PATTERN)
    name: str = Field(min_length=2, max_length=200)
    description: str = ""
    settings: dict[str, Any] = Field(default_factory=dict)


class LLMProviderCreate(BaseModel):
    provider_type: Literal["ollama", "groq", "gemini", "deepseek", "openai", "anthropic", "openai_compatible"]
    display_name: str = Field(min_length=2, max_length=120)
    base_url: str | None = None
    is_enabled: bool = True
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class LLMConfigurationCreate(BaseModel):
    provider_id: uuid.UUID
    alias: str = Field(min_length=2, max_length=80)
    model_name: str = Field(min_length=2, max_length=160)
    encrypted_api_key: bytes | None = None
    key_version: str | None = Field(default=None, max_length=64)
    temperature_default: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens_default: int = Field(default=2048, ge=1, le=200_000)
    timeout_seconds: int = Field(default=60, ge=1, le=600)
    is_default: bool = False
    is_enabled: bool = True


class ToolCreate(BaseModel):
    slug: str = Field(pattern=_SLUG_PATTERN)
    name: str = Field(min_length=2, max_length=160)
    description: str = ""
    tool_type: Literal["builtin", "mcp", "http", "custom"] = "builtin"
    risk_level: Literal["low", "medium", "high", "critical"] = "low"
    requires_approval: bool = False
    endpoint_or_ref: str = ""
    input_schema: dict[str, Any] = Field(default_factory=dict)
    is_enabled: bool = True


class AgentConfigInput(BaseModel):
    llm_configuration_id: uuid.UUID | None = None
    system_prompt: str = Field(min_length=1)
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_steps: int = Field(default=4, ge=1, le=50)
    tool_ids: list[str] = Field(default_factory=list)
    rag_config: dict[str, Any] = Field(default_factory=dict)
    hitl_policy: dict[str, Any] = Field(default_factory=dict)
    grounding_enabled: bool = True
    output_schema: dict[str, Any] | None = None


class AgentCreate(BaseModel):
    slug: str = Field(pattern=_SLUG_PATTERN)
    name: str = Field(min_length=2, max_length=160)
    description: str = ""
    agent_type: Literal["specialist", "supervisor", "router", "custom"] = "specialist"
    status: Literal["draft", "active", "archived"] = "active"
    created_by: str | None = Field(default=None, max_length=120)
    configuration: AgentConfigInput


class WorkflowCreate(BaseModel):
    slug: str = Field(pattern=_SLUG_PATTERN)
    name: str = Field(min_length=2, max_length=160)
    description: str = ""
    status: Literal["draft", "active", "archived"] = "draft"
    settings: dict[str, Any] = Field(default_factory=dict)
    created_by: str | None = Field(default=None, max_length=120)


class WorkflowNodeCreate(BaseModel):
    node_key: str = Field(min_length=1, max_length=80)
    node_type: Literal[
        "start", "end", "agent", "supervisor", "router", "tool", "rag", "kg", "hitl_gate", "verifier"
    ]
    label: str = Field(min_length=1, max_length=160)
    agent_id: uuid.UUID | None = None
    config: dict[str, Any] = Field(default_factory=dict)
    position_x: float = 0.0
    position_y: float = 0.0


class WorkflowEdgeCreate(BaseModel):
    edge_key: str = Field(min_length=1, max_length=80)
    source_node_id: uuid.UUID
    target_node_id: uuid.UUID
    condition_expression: str | None = None
    label: str = Field(default="", max_length=120)
    priority: int = 0

    @field_validator("target_node_id")
    @classmethod
    def _reject_self_loop(cls, value: uuid.UUID, info) -> uuid.UUID:
        if info.data.get("source_node_id") == value:
            raise ValueError("Workflow edge cannot connect a node to itself.")
        return value


class ConversationCreate(BaseModel):
    user_id: str = Field(min_length=1, max_length=120)
    title: str = Field(default="New Conversation", min_length=1, max_length=240)
    pinned_agent_id: uuid.UUID | None = None
    pinned_workflow_id: uuid.UUID | None = None
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class MessageCreate(BaseModel):
    conversation_id: uuid.UUID
    execution_id: uuid.UUID | None = None
    role: Literal["user", "assistant", "system", "tool"]
    content: str = Field(min_length=1)
    citations: list[dict[str, Any]] = Field(default_factory=list)
    metadata_json: dict[str, Any] = Field(default_factory=dict)


class ExecutionCreate(BaseModel):
    user_id: str = Field(min_length=1, max_length=120)
    input_query: str = Field(min_length=1)
    workflow_id: uuid.UUID | None = None
    agent_id: uuid.UUID | None = None
    agent_version_id: uuid.UUID | None = None
    conversation_id: uuid.UUID | None = None
    correlation_id: str = ""
    checkpoint_ref: str | None = None
    state_snapshot: dict[str, Any] = Field(default_factory=dict)


class ApprovalRequestCreate(BaseModel):
    execution_id: uuid.UUID
    requested_for_user: str = Field(min_length=1, max_length=120)
    kind: Literal["web_search_approval", "mcp_tool_approval", "evidence_conflict", "workflow_gate"]
    risk_level: Literal["low", "medium", "high", "critical"] = "medium"
    summary: str = Field(min_length=1)
    preview_payload: dict[str, Any] = Field(default_factory=dict)
    expires_at: datetime


class KnowledgeDocumentCreate(BaseModel):
    owner_user_id: str | None = Field(default=None, max_length=120)
    visibility: Literal["private", "workspace"] = "private"
    file_name: str = Field(min_length=1, max_length=255)
    mime_type: str = Field(min_length=1, max_length=120)
    storage_key: str = Field(min_length=1)
    file_sha256: str = Field(min_length=64, max_length=64)
    size_bytes: int = Field(gt=0)
    embedding_profile: str = Field(default="local_minilm_384", max_length=64)
    metadata_json: dict[str, Any] = Field(default_factory=dict)
