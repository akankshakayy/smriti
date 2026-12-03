"""LLM calls waiting for the on-prem relay (plan 10.24): `llm_relay_requests`.

A row lives only while its call is in flight: the app's gateway writes it, the relay on
the host claims it, runs it on the server's Ollama and writes the reply, and the
gateway reads and deletes it (the call itself is kept in its llm_snapshots row).
Cascades with the meeting.

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-03 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "llm_relay_requests",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=True,
            index=True,
        ),
        sa.Column("purpose", sa.String(100), nullable=False),
        sa.Column("model", sa.String(200), nullable=False),
        sa.Column("messages", postgresql.JSONB(), nullable=False),
        sa.Column("params", postgresql.JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("lease_token", sa.Uuid(), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reply", sa.Text(), nullable=True),
        sa.Column("reply_model", sa.String(200), nullable=True),
        sa.Column("prompt_tokens", sa.Integer(), nullable=True),
        sa.Column("completion_tokens", sa.Integer(), nullable=True),
        sa.Column("error", sa.String(200), nullable=True),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey(
                "organizations.id",
                ondelete="RESTRICT",
                name="fk_llm_relay_requests_organization_id",
            ),
            nullable=True,
            index=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "status IN ('pending', 'running', 'done', 'failed')", name="ck_llm_relay_status"
        ),
    )
    op.create_index("ix_llm_relay_requests_status", "llm_relay_requests", ["status", "created_at"])
    op.execute(
        "CREATE TRIGGER smriti_org_llm_relay_requests BEFORE INSERT OR UPDATE OF "
        "organization_id, conversation_id ON llm_relay_requests FOR EACH ROW "
        "EXECUTE FUNCTION smriti_fill_org('conversation_id', 'conversations', 'id')"
    )


def downgrade() -> None:
    op.drop_table("llm_relay_requests")
