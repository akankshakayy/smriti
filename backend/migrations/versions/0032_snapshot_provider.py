"""every LLM snapshot records its provider (CLAUDE.md rule 1)

Revision ID: 0032
Revises: 0031
Create Date: 2026-11-23 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Adding a column with a default fills existing rows without an UPDATE, so the
    # immutability trigger is not involved. Every earlier call went to the
    # OpenAI-compatible endpoint on premises. The gateway always sets it from now on.
    op.add_column(
        "llm_snapshots",
        sa.Column("provider", sa.String(40), nullable=False, server_default="openai_compatible"),
    )
    op.alter_column("llm_snapshots", "provider", server_default=None)
    op.create_index("ix_llm_snapshots_provider", "llm_snapshots", ["provider"])


def downgrade() -> None:
    op.drop_index("ix_llm_snapshots_provider", table_name="llm_snapshots")
    op.drop_column("llm_snapshots", "provider")
