"""Add users and workspace_members tables for JWT auth and RBAC.

Revision ID: 0002_auth_users_and_members
Revises: 0001_initial_schema
Create Date: 2026-12-30
"""

from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0002_auth_users_and_members"
down_revision: Union[str, None] = "0001_initial_schema"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "app"


def _schema() -> str | None:
    bind = op.get_bind()
    return None if bind.dialect.name == "sqlite" else SCHEMA


def _fk(table: str, col: str = "id") -> str:
    schema = _schema()
    return f"{schema}.{table}.{col}" if schema else f"{table}.{col}"


def upgrade() -> None:
    schema = _schema()
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("email", sa.String(255), nullable=False, unique=True),
        sa.Column("display_name", sa.String(160), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.String(24), nullable=False, server_default="user"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("role IN ('user', 'superadmin')", name="ck_users_user_global_role_valid"),
        schema=schema,
    )
    op.create_index("ix_users_email_active", "users", ["email", "is_active"], schema=schema)
    op.create_index("ix_users_deleted_at", "users", ["deleted_at"], schema=schema)

    op.create_table(
        "workspace_members",
        sa.Column("id", sa.Uuid(as_uuid=True), primary_key=True, nullable=False),
        sa.Column("workspace_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("workspaces"), ondelete="CASCADE"), nullable=False),
        sa.Column("user_id", sa.Uuid(as_uuid=True), sa.ForeignKey(_fk("users"), ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(16), nullable=False, server_default="viewer"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("workspace_id", "user_id", name="uq_workspace_members_ws_user"),
        sa.CheckConstraint("role IN ('owner', 'admin', 'builder', 'viewer')", name="ck_workspace_members_workspace_role_valid"),
        schema=schema,
    )
    op.create_index("ix_workspace_members_user", "workspace_members", ["user_id"], schema=schema)


def downgrade() -> None:
    schema = _schema()
    op.drop_table("workspace_members", schema=schema)
    op.drop_table("users", schema=schema)
