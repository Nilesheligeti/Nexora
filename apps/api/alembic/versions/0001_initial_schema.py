"""Initial persistent schema for all 17 AgentForge entities.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-30
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_initial_schema"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "app"
JSONType = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")


def _schema() -> str | None:
    bind = op.get_bind()
    return None if bind.dialect.name == "sqlite" else SCHEMA


def _fk(table: str, col: str = "id") -> str:
    schema = _schema()
    return f"{schema}.{table}.{col}" if schema else f"{table}.{col}"


def upgrade() -> None:
    schema = _schema()
    if schema is not None:
        op.execute(f"CREATE SCHEMA IF NOT EXISTS {schema}")

    # 1. Workspaces
    op.create_table(
        "workspaces",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("slug", sa.String(100), nullable=False, unique=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("settings", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        schema=schema,
    )
    op.create_index("ix_workspaces_deleted_at", "workspaces", ["deleted_at"], schema=schema)

    # 2. LLM Providers
    op.create_table(
        "llm_providers",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("provider_type", sa.String(40), nullable=False),
        sa.Column("display_name", sa.String(120), nullable=False),
        sa.Column("base_url", sa.Text(), nullable=True),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("metadata_json", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("workspace_id", "display_name", name="uq_llm_providers_ws_name"),
        sa.CheckConstraint(
            "provider_type IN ('openai', 'groq', 'anthropic', 'gemini', 'ollama', 'openai_compatible')",
            name="ck_llm_providers_provider_type_valid",
        ),
        schema=schema,
    )
    op.create_index("ix_llm_providers_ws_enabled", "llm_providers", ["workspace_id", "is_enabled"], schema=schema)

    # 3. LLM Configurations
    op.create_table(
        "llm_configurations",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("provider_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("llm_providers"), ondelete="CASCADE"), nullable=False),
        sa.Column("alias", sa.String(80), nullable=False),
        sa.Column("model_name", sa.String(160), nullable=False),
        sa.Column("encrypted_api_key", sa.LargeBinary(), nullable=True),
        sa.Column("key_version", sa.String(64), nullable=True),
        sa.Column("temperature_default", sa.Float(), nullable=False, server_default="0.2"),
        sa.Column("max_tokens_default", sa.Integer(), nullable=False, server_default="2048"),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default="60"),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("workspace_id", "alias", name="uq_llm_configs_ws_alias"),
        sa.CheckConstraint("temperature_default >= 0 AND temperature_default <= 2", name="ck_llm_configurations_temp_range"),
        sa.CheckConstraint("max_tokens_default >= 1 AND max_tokens_default <= 200000", name="ck_llm_configurations_max_tokens_range"),
        sa.CheckConstraint("timeout_seconds >= 1 AND timeout_seconds <= 600", name="ck_llm_configurations_timeout_range"),
        schema=schema,
    )
    op.create_index("ix_llm_configs_ws_provider", "llm_configurations", ["workspace_id", "provider_id"], schema=schema)

    # 4. Tools
    op.create_table(
        "tools",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("slug", sa.String(100), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("tool_type", sa.String(24), nullable=False, server_default="builtin"),
        sa.Column("risk_level", sa.String(16), nullable=False, server_default="low"),
        sa.Column("requires_approval", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("endpoint_or_ref", sa.Text(), nullable=False, server_default=""),
        sa.Column("input_schema", JSONType, nullable=False),
        sa.Column("is_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("workspace_id", "slug", name="uq_tools_ws_slug"),
        sa.CheckConstraint("tool_type IN ('builtin', 'mcp', 'http', 'custom')", name="ck_tools_tool_type_valid"),
        sa.CheckConstraint("risk_level IN ('low', 'medium', 'high', 'critical')", name="ck_tools_risk_level_valid"),
        schema=schema,
    )
    op.create_index("ix_tools_ws_type_enabled", "tools", ["workspace_id", "tool_type", "is_enabled"], schema=schema)

    # 5. Agents (active_version_id FK added after agent_versions creation on Postgres)
    op.create_table(
        "agents",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("slug", sa.String(100), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("agent_type", sa.String(24), nullable=False, server_default="specialist"),
        sa.Column("status", sa.String(24), nullable=False, server_default="active"),
        sa.Column("active_version_id", sa.Uuid(as_uuid=True), nullable=True),
        sa.Column("created_by", sa.String(120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("workspace_id", "slug", name="uq_agents_ws_slug"),
        sa.CheckConstraint("agent_type IN ('specialist', 'supervisor', 'router', 'custom')", name="ck_agents_agent_type_valid"),
        sa.CheckConstraint("status IN ('draft', 'active', 'archived')", name="ck_agents_agent_status_valid"),
        schema=schema,
    )
    op.create_index("ix_agents_ws_status", "agents", ["workspace_id", "status"], schema=schema)

    # 6. Agent Configurations
    op.create_table(
        "agent_configurations",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("agent_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("agents"), ondelete="CASCADE"), nullable=False),
        sa.Column("llm_configuration_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("llm_configurations"), ondelete="SET NULL"), nullable=True),
        sa.Column("system_prompt", sa.Text(), nullable=False),
        sa.Column("temperature", sa.Float(), nullable=False, server_default="0.2"),
        sa.Column("max_steps", sa.Integer(), nullable=False, server_default="4"),
        sa.Column("tool_ids", JSONType, nullable=False),
        sa.Column("rag_config", JSONType, nullable=False),
        sa.Column("hitl_policy", JSONType, nullable=False),
        sa.Column("grounding_enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("output_schema", JSONType, nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("agent_id", name="uq_agent_configs_agent_id"),
        sa.CheckConstraint("temperature >= 0 AND temperature <= 2", name="ck_agent_configurations_temperature_range"),
        sa.CheckConstraint("max_steps >= 1 AND max_steps <= 50", name="ck_agent_configurations_max_steps_range"),
        schema=schema,
    )
    op.create_index("ix_agent_configs_ws", "agent_configurations", ["workspace_id"], schema=schema)

    # 7. Agent Versions
    op.create_table(
        "agent_versions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("agent_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("agents"), ondelete="CASCADE"), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("snapshot", JSONType, nullable=False),
        sa.Column("checksum", sa.String(64), nullable=False),
        sa.Column("change_note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("agent_id", "version_number", name="uq_agent_versions_agent_ver"),
        sa.CheckConstraint("version_number >= 1", name="ck_agent_versions_version_positive"),
        schema=schema,
    )
    op.create_index("ix_agent_versions_ws_agent", "agent_versions", ["workspace_id", "agent_id", "version_number"], schema=schema)

    if schema is not None:
        op.create_foreign_key(
            "fk_agents_active_version_id",
            "agents",
            "agent_versions",
            ["active_version_id"],
            ["id"],
            source_schema=schema,
            referent_schema=schema,
            ondelete="SET NULL",
        )

    # 8. Workflows
    op.create_table(
        "workflows",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("slug", sa.String(100), nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("description", sa.Text(), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column("version_number", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("settings", JSONType, nullable=False),
        sa.Column("created_by", sa.String(120), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("workspace_id", "slug", name="uq_workflows_ws_slug"),
        sa.CheckConstraint("status IN ('draft', 'active', 'archived')", name="ck_workflows_workflow_status_valid"),
        sa.CheckConstraint("version_number >= 1", name="ck_workflows_workflow_ver_positive"),
        schema=schema,
    )
    op.create_index("ix_workflows_ws_status", "workflows", ["workspace_id", "status"], schema=schema)

    # 9. Workflow Nodes
    op.create_table(
        "workflow_nodes",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("workflow_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workflows"), ondelete="CASCADE"), nullable=False),
        sa.Column("node_key", sa.String(80), nullable=False),
        sa.Column("node_type", sa.String(24), nullable=False),
        sa.Column("label", sa.String(160), nullable=False),
        sa.Column("agent_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("agents"), ondelete="SET NULL"), nullable=True),
        sa.Column("config", JSONType, nullable=False),
        sa.Column("position_x", sa.Float(), nullable=False, server_default="0"),
        sa.Column("position_y", sa.Float(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("workflow_id", "node_key", name="uq_workflow_nodes_wf_key"),
        sa.CheckConstraint(
            "node_type IN ('start', 'end', 'agent', 'supervisor', 'router', 'tool', 'rag', 'kg', 'hitl_gate', 'verifier')",
            name="ck_workflow_nodes_node_type_valid",
        ),
        schema=schema,
    )
    op.create_index("ix_workflow_nodes_ws_wf", "workflow_nodes", ["workspace_id", "workflow_id"], schema=schema)

    # 10. Workflow Edges
    op.create_table(
        "workflow_edges",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("workflow_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workflows"), ondelete="CASCADE"), nullable=False),
        sa.Column("edge_key", sa.String(80), nullable=False),
        sa.Column("source_node_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workflow_nodes"), ondelete="CASCADE"), nullable=False),
        sa.Column("target_node_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workflow_nodes"), ondelete="CASCADE"), nullable=False),
        sa.Column("condition_expression", sa.Text(), nullable=True),
        sa.Column("label", sa.String(120), nullable=False, server_default=""),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("workflow_id", "edge_key", name="uq_workflow_edges_wf_key"),
        sa.CheckConstraint("source_node_id <> target_node_id", name="ck_workflow_edges_no_self_loop"),
        schema=schema,
    )
    op.create_index("ix_workflow_edges_ws_wf", "workflow_edges", ["workspace_id", "workflow_id"], schema=schema)

    # 11. Conversations
    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.String(120), nullable=False),
        sa.Column("title", sa.String(240), nullable=False, server_default="New Conversation"),
        sa.Column("pinned_agent_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("agents"), ondelete="SET NULL"), nullable=True),
        sa.Column("pinned_workflow_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workflows"), ondelete="SET NULL"), nullable=True),
        sa.Column("metadata_json", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        schema=schema,
    )
    op.create_index("ix_conversations_ws_user_updated", "conversations", ["workspace_id", "user_id", "updated_at"], schema=schema)

    # 12. Executions
    op.create_table(
        "executions",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("workflow_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workflows"), ondelete="SET NULL"), nullable=True),
        sa.Column("agent_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("agents"), ondelete="SET NULL"), nullable=True),
        sa.Column("agent_version_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("agent_versions"), ondelete="SET NULL"), nullable=True),
        sa.Column("conversation_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("conversations"), ondelete="SET NULL"), nullable=True),
        sa.Column("user_id", sa.String(120), nullable=False),
        sa.Column("status", sa.String(24), nullable=False, server_default="QUEUED"),
        sa.Column("input_query", sa.Text(), nullable=False),
        sa.Column("output_text", sa.Text(), nullable=True),
        sa.Column("state_snapshot", JSONType, nullable=False),
        sa.Column("checkpoint_ref", sa.String(200), nullable=True),
        sa.Column("route", sa.String(64), nullable=True),
        sa.Column("grounding_action", sa.String(24), nullable=True),
        sa.Column("grounding_report", JSONType, nullable=True),
        sa.Column("evaluation_score", sa.Integer(), nullable=True),
        sa.Column("tokens_prompt", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("tokens_completion", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("cost_usd", sa.Numeric(12, 6), nullable=False, server_default="0"),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("correlation_id", sa.String(80), nullable=False, server_default=""),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('QUEUED', 'RUNNING', 'WAITING_HITL', 'VERIFYING', 'COMPLETED', 'CANCELLED', 'FAILED')",
            name="ck_executions_execution_status_valid",
        ),
        sa.CheckConstraint(
            "grounding_action IS NULL OR grounding_action IN ('pass', 'repair', 'abstain', 'not_required')",
            name="ck_executions_grounding_action_valid",
        ),
        sa.CheckConstraint(
            "evaluation_score IS NULL OR (evaluation_score >= 0 AND evaluation_score <= 100)",
            name="ck_executions_eval_score_range",
        ),
        schema=schema,
    )
    op.create_index("ix_executions_ws_status_created", "executions", ["workspace_id", "status", "created_at"], schema=schema)
    op.create_index("ix_executions_conv_created", "executions", ["conversation_id", "created_at"], schema=schema)

    # 13. Messages
    op.create_table(
        "messages",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("conversation_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("conversations"), ondelete="CASCADE"), nullable=False),
        sa.Column("execution_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("executions"), ondelete="SET NULL"), nullable=True),
        sa.Column("role", sa.String(20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("citations", JSONType, nullable=False),
        sa.Column("metadata_json", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("role IN ('user', 'assistant', 'system', 'tool')", name="ck_messages_message_role_valid"),
        schema=schema,
    )
    op.create_index("ix_messages_ws_conv_created", "messages", ["workspace_id", "conversation_id", "created_at"], schema=schema)

    # 14. Execution Events
    op.create_table(
        "execution_events",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("execution_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("executions"), ondelete="CASCADE"), nullable=False),
        sa.Column("sequence_no", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("node_key", sa.String(80), nullable=True),
        sa.Column("payload", JSONType, nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("execution_id", "sequence_no", name="uq_exec_events_exec_seq"),
        sa.CheckConstraint("sequence_no >= 1", name="ck_execution_events_seq_positive"),
        schema=schema,
    )
    op.create_index("ix_exec_events_ws_exec_seq", "execution_events", ["workspace_id", "execution_id", "sequence_no"], schema=schema)

    # 15. Execution Logs
    op.create_table(
        "execution_logs",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("execution_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("executions"), ondelete="CASCADE"), nullable=False),
        sa.Column("node_key", sa.String(80), nullable=True),
        sa.Column("level", sa.String(16), nullable=False, server_default="INFO"),
        sa.Column("logger_name", sa.String(120), nullable=False, server_default="agentforge.runtime"),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("context", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("level IN ('DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL')", name="ck_execution_logs_log_level_valid"),
        schema=schema,
    )
    op.create_index("ix_exec_logs_ws_exec_created", "execution_logs", ["workspace_id", "execution_id", "created_at"], schema=schema)

    # 16. Approval Requests
    op.create_table(
        "approval_requests",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("execution_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("executions"), ondelete="CASCADE"), nullable=False),
        sa.Column("requested_for_user", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(40), nullable=False),
        sa.Column("risk_level", sa.String(16), nullable=False, server_default="medium"),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("preview_payload", JSONType, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="PENDING"),
        sa.Column("decided_by", sa.String(120), nullable=True),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.Column("edited_payload", JSONType, nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint(
            "kind IN ('web_search_approval', 'mcp_tool_approval', 'evidence_conflict', 'workflow_gate')",
            name="ck_approval_requests_approval_kind_valid",
        ),
        sa.CheckConstraint("risk_level IN ('low', 'medium', 'high', 'critical')", name="ck_approval_requests_approval_risk_valid"),
        sa.CheckConstraint("status IN ('PENDING', 'APPROVED', 'REJECTED', 'EDITED', 'EXPIRED')", name="ck_approval_requests_approval_status_valid"),
        schema=schema,
    )
    op.create_index("ix_approvals_ws_user_status", "approval_requests", ["workspace_id", "requested_for_user", "status", "expires_at"], schema=schema)
    op.create_index("ix_approvals_exec", "approval_requests", ["execution_id"], schema=schema)

    # 17. Knowledge Documents
    op.create_table(
        "knowledge_documents",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("owner_user_id", sa.String(120), nullable=True),
        sa.Column("visibility", sa.String(16), nullable=False, server_default="private"),
        sa.Column("file_name", sa.String(255), nullable=False),
        sa.Column("mime_type", sa.String(120), nullable=False),
        sa.Column("storage_key", sa.Text(), nullable=False),
        sa.Column("file_sha256", sa.String(64), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("embedding_profile", sa.String(64), nullable=False, server_default="local_minilm_384"),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("page_count", sa.Integer(), nullable=True),
        sa.Column("chunk_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("metadata_json", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("visibility IN ('private', 'workspace')", name="ck_knowledge_documents_doc_visibility_valid"),
        sa.CheckConstraint("status IN ('pending', 'indexing', 'ready', 'failed', 'deleting')", name="ck_knowledge_documents_doc_status_valid"),
        sa.CheckConstraint("size_bytes > 0", name="ck_knowledge_documents_doc_size_positive"),
        sa.CheckConstraint("chunk_count >= 0", name="ck_knowledge_documents_doc_chunks_nonneg"),
        schema=schema,
    )
    op.create_index("ix_knowledge_docs_ws_vis_status", "knowledge_documents", ["workspace_id", "visibility", "owner_user_id", "status"], schema=schema)
    op.create_index("ix_knowledge_docs_ws_sha", "knowledge_documents", ["workspace_id", "file_sha256"], schema=schema)


def downgrade() -> None:
    schema = _schema()
    op.drop_table("knowledge_documents", schema=schema)
    op.drop_table("approval_requests", schema=schema)
    op.drop_table("execution_logs", schema=schema)
    op.drop_table("execution_events", schema=schema)
    op.drop_table("messages", schema=schema)
    op.drop_table("executions", schema=schema)
    op.drop_table("conversations", schema=schema)
    op.drop_table("workflow_edges", schema=schema)
    op.drop_table("workflow_nodes", schema=schema)
    op.drop_table("workflows", schema=schema)
    if schema is not None:
        op.drop_constraint("fk_agents_active_version_id", "agents", schema=schema, type_="foreignkey")
    op.drop_table("agent_versions", schema=schema)
    op.drop_table("agent_configurations", schema=schema)
    op.drop_table("agents", schema=schema)
    op.drop_table("tools", schema=schema)
    op.drop_table("llm_configurations", schema=schema)
    op.drop_table("llm_providers", schema=schema)
    op.drop_table("workspaces", schema=schema)
