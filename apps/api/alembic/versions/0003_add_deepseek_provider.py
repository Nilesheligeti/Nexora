"""Expand llm_providers.provider_type CHECK constraint to include DeepSeek.

Revision ID: 0003_add_deepseek_provider
Revises: 0002_auth_users_and_members
Create Date: 2026-12-31
"""

from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0003_add_deepseek_provider"
down_revision: Union[str, None] = "0002_auth_users_and_members"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "app"
_NEW_CHECK = (
    "provider_type IN ('ollama', 'groq', 'gemini', 'deepseek', 'openai', 'anthropic', 'openai_compatible')"
)
_OLD_CHECK = "provider_type IN ('openai', 'groq', 'anthropic', 'gemini', 'ollama', 'openai_compatible')"


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("llm_providers", recreate="always") as batch_op:
            batch_op.drop_constraint("ck_llm_providers_provider_type_valid", type_="check")
            batch_op.create_check_constraint("ck_llm_providers_provider_type_valid", _NEW_CHECK)
        return
    # Handle both the naming-convention-doubled name created by 0001 and the canonical name.
    op.execute(
        f"ALTER TABLE {SCHEMA}.llm_providers DROP CONSTRAINT IF EXISTS ck_llm_providers_ck_llm_providers_provider_type_valid"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.llm_providers DROP CONSTRAINT IF EXISTS ck_llm_providers_provider_type_valid"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.llm_providers ADD CONSTRAINT ck_llm_providers_provider_type_valid CHECK ({_NEW_CHECK})"
    )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        with op.batch_alter_table("llm_providers", recreate="always") as batch_op:
            batch_op.drop_constraint("ck_llm_providers_provider_type_valid", type_="check")
            batch_op.create_check_constraint("ck_llm_providers_provider_type_valid", _OLD_CHECK)
        return
    op.execute(
        f"ALTER TABLE {SCHEMA}.llm_providers DROP CONSTRAINT IF EXISTS ck_llm_providers_ck_llm_providers_provider_type_valid"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.llm_providers DROP CONSTRAINT IF EXISTS ck_llm_providers_provider_type_valid"
    )
    op.execute(
        f"ALTER TABLE {SCHEMA}.llm_providers ADD CONSTRAINT ck_llm_providers_provider_type_valid CHECK ({_OLD_CHECK})"
    )
