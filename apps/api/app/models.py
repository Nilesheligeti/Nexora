"""SQLAlchemy 2.0 ORM models for all 17 persistent AgentForge entities.

Targets PostgreSQL 16 (`app` schema, native UUID, JSONB, TIMESTAMPTZ) while remaining
compatible with file-backed SQLite for local offline integration tests via type variants
and `schema_translate_map={"app": None}`.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    JSON,
    LargeBinary,
    MetaData,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

APP_SCHEMA = "app"
JSONType = JSON().with_variant(JSONB(), "postgresql")


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    metadata = MetaData(schema=APP_SCHEMA, naming_convention=NAMING_CONVENTION)


class TimestampMixin:
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        default=_utcnow,
        onupdate=_utcnow,
        server_default=func.now(),
    )


class SoftDeleteMixin:
    deleted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True, default=None, index=True
    )

    @property
    def is_deleted(self) -> bool:
        return self.deleted_at is not None


# ---------------------------------------------------------------------------
# 1. Workspaces (tenant isolation boundary)
# ---------------------------------------------------------------------------
class Workspace(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "workspaces"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    slug: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    settings: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)


# ---------------------------------------------------------------------------
# Auth Users & Workspace Memberships (RBAC)
# ---------------------------------------------------------------------------
class User(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'superadmin')", name="user_global_role_valid"),
        Index("ix_users_email_active", "email", "is_active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False)
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str] = mapped_column(String(24), nullable=False, default="user")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkspaceMember(TimestampMixin, Base):
    __tablename__ = "workspace_members"
    __table_args__ = (
        UniqueConstraint("workspace_id", "user_id", name="uq_workspace_members_ws_user"),
        CheckConstraint("role IN ('owner', 'admin', 'builder', 'viewer')", name="workspace_role_valid"),
        Index("ix_workspace_members_user", "user_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.users.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False, default="viewer")


# ---------------------------------------------------------------------------
# 2. LLM Providers & 3. LLM Configurations
# ---------------------------------------------------------------------------
class LLMProvider(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "llm_providers"
    __table_args__ = (
        UniqueConstraint("workspace_id", "display_name", name="uq_llm_providers_ws_name"),
        CheckConstraint(
            "provider_type IN ('ollama', 'groq', 'gemini', 'deepseek', 'openai', 'anthropic', 'openai_compatible')",
            name="provider_type_valid",
        ),
        Index("ix_llm_providers_ws_enabled", "workspace_id", "is_enabled"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    provider_type: Mapped[str] = mapped_column(String(40), nullable=False)
    display_name: Mapped[str] = mapped_column(String(120), nullable=False)
    base_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)

    configurations: Mapped[list["LLMConfiguration"]] = relationship(
        back_populates="provider", cascade="all, delete-orphan"
    )


class LLMConfiguration(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "llm_configurations"
    __table_args__ = (
        UniqueConstraint("workspace_id", "alias", name="uq_llm_configs_ws_alias"),
        CheckConstraint("temperature_default >= 0 AND temperature_default <= 2", name="temp_range"),
        CheckConstraint("max_tokens_default >= 1 AND max_tokens_default <= 200000", name="max_tokens_range"),
        CheckConstraint("timeout_seconds >= 1 AND timeout_seconds <= 600", name="timeout_range"),
        Index("ix_llm_configs_ws_provider", "workspace_id", "provider_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    provider_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.llm_providers.id", ondelete="CASCADE"), nullable=False
    )
    alias: Mapped[str] = mapped_column(String(80), nullable=False)
    model_name: Mapped[str] = mapped_column(String(160), nullable=False)
    encrypted_api_key: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    key_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    temperature_default: Mapped[float] = mapped_column(Float, nullable=False, default=0.2)
    max_tokens_default: Mapped[int] = mapped_column(Integer, nullable=False, default=2048)
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=60)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    provider: Mapped["LLMProvider"] = relationship(back_populates="configurations")


# ---------------------------------------------------------------------------
# 4. Tools
# ---------------------------------------------------------------------------
class Tool(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "tools"
    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_tools_ws_slug"),
        CheckConstraint("tool_type IN ('builtin', 'mcp', 'http', 'custom')", name="tool_type_valid"),
        CheckConstraint("risk_level IN ('low', 'medium', 'high', 'critical')", name="risk_level_valid"),
        Index("ix_tools_ws_type_enabled", "workspace_id", "tool_type", "is_enabled"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    tool_type: Mapped[str] = mapped_column(String(24), nullable=False, default="builtin")
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False, default="low")
    requires_approval: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    endpoint_or_ref: Mapped[str] = mapped_column(Text, nullable=False, default="")
    input_schema: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    is_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


# ---------------------------------------------------------------------------
# 5. Agents, 6. Agent Configurations, 7. Agent Versions
# ---------------------------------------------------------------------------
class Agent(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "agents"
    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_agents_ws_slug"),
        CheckConstraint("agent_type IN ('specialist', 'supervisor', 'router', 'custom')", name="agent_type_valid"),
        CheckConstraint("status IN ('draft', 'active', 'archived')", name="agent_status_valid"),
        Index("ix_agents_ws_status", "workspace_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    agent_type: Mapped[str] = mapped_column(String(24), nullable=False, default="specialist")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="active")
    active_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(
            f"{APP_SCHEMA}.agent_versions.id",
            ondelete="SET NULL",
            use_alter=True,
            name="fk_agents_active_version_id",
        ),
        nullable=True,
    )
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)

    configuration: Mapped["AgentConfiguration | None"] = relationship(
        back_populates="agent", uselist=False, cascade="all, delete-orphan"
    )
    versions: Mapped[list["AgentVersion"]] = relationship(
        back_populates="agent",
        foreign_keys="AgentVersion.agent_id",
        cascade="all, delete-orphan",
        order_by="AgentVersion.version_number.desc()",
    )


class AgentConfiguration(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "agent_configurations"
    __table_args__ = (
        UniqueConstraint("agent_id", name="uq_agent_configs_agent_id"),
        CheckConstraint("temperature >= 0 AND temperature <= 2", name="temperature_range"),
        CheckConstraint("max_steps >= 1 AND max_steps <= 50", name="max_steps_range"),
        Index("ix_agent_configs_ws", "workspace_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.agents.id", ondelete="CASCADE"), nullable=False
    )
    llm_configuration_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.llm_configurations.id", ondelete="SET NULL"), nullable=True
    )
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False)
    temperature: Mapped[float] = mapped_column(Float, nullable=False, default=0.2)
    max_steps: Mapped[int] = mapped_column(Integer, nullable=False, default=4)
    tool_ids: Mapped[list[str]] = mapped_column(JSONType, nullable=False, default=list)
    rag_config: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    hitl_policy: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    grounding_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    output_schema: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)

    agent: Mapped["Agent"] = relationship(back_populates="configuration")


class AgentVersion(TimestampMixin, Base):
    """Immutable snapshot of an agent's configuration for reproducible execution."""

    __tablename__ = "agent_versions"
    __table_args__ = (
        UniqueConstraint("agent_id", "version_number", name="uq_agent_versions_agent_ver"),
        CheckConstraint("version_number >= 1", name="version_positive"),
        Index("ix_agent_versions_ws_agent", "workspace_id", "agent_id", "version_number"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    agent_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.agents.id", ondelete="CASCADE"), nullable=False
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    change_note: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)

    agent: Mapped["Agent"] = relationship(back_populates="versions", foreign_keys=[agent_id])


# ---------------------------------------------------------------------------
# 8. Workflows, 9. Workflow Nodes, 10. Workflow Edges
# ---------------------------------------------------------------------------
class Workflow(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "workflows"
    __table_args__ = (
        UniqueConstraint("workspace_id", "slug", name="uq_workflows_ws_slug"),
        CheckConstraint("status IN ('draft', 'active', 'archived')", name="workflow_status_valid"),
        CheckConstraint("version_number >= 1", name="workflow_ver_positive"),
        Index("ix_workflows_ws_status", "workspace_id", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    slug: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="draft")
    version_number: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    settings: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)

    nodes: Mapped[list["WorkflowNode"]] = relationship(
        back_populates="workflow", cascade="all, delete-orphan"
    )
    edges: Mapped[list["WorkflowEdge"]] = relationship(
        back_populates="workflow", cascade="all, delete-orphan"
    )


class WorkflowNode(TimestampMixin, Base):
    __tablename__ = "workflow_nodes"
    __table_args__ = (
        UniqueConstraint("workflow_id", "node_key", name="uq_workflow_nodes_wf_key"),
        CheckConstraint(
            "node_type IN ('start', 'end', 'agent', 'supervisor', 'router', 'tool', 'rag', 'kg', 'hitl_gate', 'verifier')",
            name="node_type_valid",
        ),
        Index("ix_workflow_nodes_ws_wf", "workspace_id", "workflow_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workflows.id", ondelete="CASCADE"), nullable=False
    )
    node_key: Mapped[str] = mapped_column(String(80), nullable=False)
    node_type: Mapped[str] = mapped_column(String(24), nullable=False)
    label: Mapped[str] = mapped_column(String(160), nullable=False)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.agents.id", ondelete="SET NULL"), nullable=True
    )
    config: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    position_x: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)
    position_y: Mapped[float] = mapped_column(Float, nullable=False, default=0.0)

    workflow: Mapped["Workflow"] = relationship(back_populates="nodes")


class WorkflowEdge(TimestampMixin, Base):
    __tablename__ = "workflow_edges"
    __table_args__ = (
        UniqueConstraint("workflow_id", "edge_key", name="uq_workflow_edges_wf_key"),
        CheckConstraint("source_node_id <> target_node_id", name="no_self_loop"),
        Index("ix_workflow_edges_ws_wf", "workspace_id", "workflow_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workflows.id", ondelete="CASCADE"), nullable=False
    )
    edge_key: Mapped[str] = mapped_column(String(80), nullable=False)
    source_node_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workflow_nodes.id", ondelete="CASCADE"), nullable=False
    )
    target_node_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workflow_nodes.id", ondelete="CASCADE"), nullable=False
    )
    condition_expression: Mapped[str | None] = mapped_column(Text, nullable=True)
    label: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    workflow: Mapped["Workflow"] = relationship(back_populates="edges")


# ---------------------------------------------------------------------------
# 11. Conversations & 12. Messages
# ---------------------------------------------------------------------------
class Conversation(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "conversations"
    __table_args__ = (Index("ix_conversations_ws_user_updated", "workspace_id", "user_id", "updated_at"),)

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[str] = mapped_column(String(120), nullable=False)
    title: Mapped[str] = mapped_column(String(240), nullable=False, default="New Conversation")
    pinned_agent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.agents.id", ondelete="SET NULL"), nullable=True
    )
    pinned_workflow_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workflows.id", ondelete="SET NULL"), nullable=True
    )
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)

    messages: Mapped[list["Message"]] = relationship(
        back_populates="conversation", cascade="all, delete-orphan", order_by="Message.created_at.asc()"
    )


class Message(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "messages"
    __table_args__ = (
        CheckConstraint("role IN ('user', 'assistant', 'system', 'tool')", name="message_role_valid"),
        Index("ix_messages_ws_conv_created", "workspace_id", "conversation_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.conversations.id", ondelete="CASCADE"), nullable=False
    )
    execution_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey(f"{APP_SCHEMA}.executions.id", ondelete="SET NULL", use_alter=True, name="fk_messages_execution_id"),
        nullable=True,
    )
    role: Mapped[str] = mapped_column(String(20), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSONType, nullable=False, default=list)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)

    conversation: Mapped["Conversation"] = relationship(back_populates="messages")


# ---------------------------------------------------------------------------
# 13. Executions, 14. Execution Events, 15. Execution Logs
# ---------------------------------------------------------------------------
class Execution(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "executions"
    __table_args__ = (
        CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'WAITING_HITL', 'VERIFYING', 'COMPLETED', 'CANCELLED', 'FAILED')",
            name="execution_status_valid",
        ),
        CheckConstraint(
            "grounding_action IS NULL OR grounding_action IN ('pass', 'repair', 'abstain', 'not_required')",
            name="grounding_action_valid",
        ),
        CheckConstraint(
            "evaluation_score IS NULL OR (evaluation_score >= 0 AND evaluation_score <= 100)",
            name="eval_score_range",
        ),
        Index("ix_executions_ws_status_created", "workspace_id", "status", "created_at"),
        Index("ix_executions_conv_created", "conversation_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    workflow_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workflows.id", ondelete="SET NULL"), nullable=True
    )
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.agents.id", ondelete="SET NULL"), nullable=True
    )
    agent_version_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.agent_versions.id", ondelete="SET NULL"), nullable=True
    )
    conversation_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.conversations.id", ondelete="SET NULL"), nullable=True
    )
    user_id: Mapped[str] = mapped_column(String(120), nullable=False)
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="QUEUED")
    input_query: Mapped[str] = mapped_column(Text, nullable=False)
    output_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Persisted graph/execution snapshot so paused or interrupted runs survive restarts.
    state_snapshot: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    checkpoint_ref: Mapped[str | None] = mapped_column(String(200), nullable=True)
    route: Mapped[str | None] = mapped_column(String(64), nullable=True)
    grounding_action: Mapped[str | None] = mapped_column(String(24), nullable=True)
    grounding_report: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    evaluation_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    tokens_prompt: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_completion: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    cost_usd: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False, default=Decimal("0"))
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(80), nullable=False, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    events: Mapped[list["ExecutionEvent"]] = relationship(
        back_populates="execution", cascade="all, delete-orphan", order_by="ExecutionEvent.sequence_no.asc()"
    )
    logs: Mapped[list["ExecutionLog"]] = relationship(
        back_populates="execution", cascade="all, delete-orphan", order_by="ExecutionLog.created_at.asc()"
    )
    approval_requests: Mapped[list["ApprovalRequest"]] = relationship(
        back_populates="execution", cascade="all, delete-orphan"
    )


class ExecutionEvent(TimestampMixin, Base):
    __tablename__ = "execution_events"
    __table_args__ = (
        UniqueConstraint("execution_id", "sequence_no", name="uq_exec_events_exec_seq"),
        CheckConstraint("sequence_no >= 1", name="seq_positive"),
        Index("ix_exec_events_ws_exec_seq", "workspace_id", "execution_id", "sequence_no"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.executions.id", ondelete="CASCADE"), nullable=False
    )
    sequence_no: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    node_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=_utcnow, server_default=func.now()
    )

    execution: Mapped["Execution"] = relationship(back_populates="events")


class ExecutionLog(TimestampMixin, Base):
    __tablename__ = "execution_logs"
    __table_args__ = (
        CheckConstraint("level IN ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')", name="log_level_valid"),
        Index("ix_exec_logs_ws_exec_created", "workspace_id", "execution_id", "created_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.executions.id", ondelete="CASCADE"), nullable=False
    )
    node_key: Mapped[str | None] = mapped_column(String(80), nullable=True)
    level: Mapped[str] = mapped_column(String(16), nullable=False, default="INFO")
    logger_name: Mapped[str] = mapped_column(String(120), nullable=False, default="agentforge.runtime")
    message: Mapped[str] = mapped_column(Text, nullable=False)
    context: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)

    execution: Mapped["Execution"] = relationship(back_populates="logs")


# ---------------------------------------------------------------------------
# 16. Approval Requests (HITL)
# ---------------------------------------------------------------------------
class ApprovalRequest(TimestampMixin, Base):
    __tablename__ = "approval_requests"
    __table_args__ = (
        CheckConstraint(
            "kind IN ('web_search_approval', 'mcp_tool_approval', 'evidence_conflict', 'workflow_gate')",
            name="approval_kind_valid",
        ),
        CheckConstraint("risk_level IN ('low', 'medium', 'high', 'critical')", name="approval_risk_valid"),
        CheckConstraint(
            "status IN ('PENDING', 'APPROVED', 'REJECTED', 'EDITED', 'EXPIRED')",
            name="approval_status_valid",
        ),
        Index("ix_approvals_ws_user_status", "workspace_id", "requested_for_user", "status", "expires_at"),
        Index("ix_approvals_exec", "execution_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    execution_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.executions.id", ondelete="CASCADE"), nullable=False
    )
    requested_for_user: Mapped[str] = mapped_column(String(120), nullable=False)
    kind: Mapped[str] = mapped_column(String(40), nullable=False)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False, default="medium")
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    preview_payload: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="PENDING")
    decided_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    edited_payload: Mapped[dict[str, Any] | None] = mapped_column(JSONType, nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    execution: Mapped["Execution"] = relationship(back_populates="approval_requests")


# ---------------------------------------------------------------------------
# 17. Knowledge Documents
# ---------------------------------------------------------------------------
class KnowledgeDocument(TimestampMixin, SoftDeleteMixin, Base):
    __tablename__ = "knowledge_documents"
    __table_args__ = (
        CheckConstraint("visibility IN ('private', 'workspace')", name="doc_visibility_valid"),
        CheckConstraint(
            "status IN ('pending', 'indexing', 'ready', 'failed', 'deleting')",
            name="doc_status_valid",
        ),
        CheckConstraint("size_bytes > 0", name="doc_size_positive"),
        CheckConstraint("chunk_count >= 0", name="doc_chunks_nonneg"),
        Index("ix_knowledge_docs_ws_vis_status", "workspace_id", "visibility", "owner_user_id", "status"),
        Index("ix_knowledge_docs_ws_sha", "workspace_id", "file_sha256"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), ForeignKey(f"{APP_SCHEMA}.workspaces.id", ondelete="CASCADE"), nullable=False
    )
    owner_user_id: Mapped[str | None] = mapped_column(String(120), nullable=True)
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, default="private")
    file_name: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(120), nullable=False)
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    file_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    embedding_profile: Mapped[str] = mapped_column(String(64), nullable=False, default="local_minilm_384")
    status: Mapped[str] = mapped_column(String(24), nullable=False, default="pending")
    page_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    chunk_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    metadata_json: Mapped[dict[str, Any]] = mapped_column(JSONType, nullable=False, default=dict)
