"""Smriti Assistant (plan 11.7): assistant_messages (a person's message and its answer
from the app guide; only they see it; carries their organization).

Revision ID: 0059
Revises: 0058
Create Date: 2026-12-18 19:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0059"
down_revision: str | None = "0058"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = ("pending", "answered", "unknown", "stopped", "failed")


def upgrade() -> None:
    op.create_table(
        "assistant_messages",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("thread_id", sa.Uuid(), nullable=False, index=True),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("page", sa.String(300)),
        sa.Column(
            "status",
            sa.Enum(
                *STATUSES,
                name="assistant_message_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("answer", postgresql.JSONB(astext_type=sa.Text())),
        sa.Column("follow_up", sa.Text()),
        sa.Column("dropped", postgresql.JSONB(astext_type=sa.Text())),
        sa.Column("shown", postgresql.JSONB(astext_type=sa.Text())),
        sa.Column("job_id", sa.Uuid(), sa.ForeignKey("jobs.id", ondelete="SET NULL")),
        sa.Column("run_id", sa.Uuid(), sa.ForeignKey("agent_runs.id", ondelete="SET NULL")),
        sa.Column("error", sa.Text()),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
            index=True,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.execute(
        "CREATE TRIGGER smriti_org_assistant_messages BEFORE INSERT OR UPDATE OF "
        "organization_id, user_id ON assistant_messages FOR EACH ROW EXECUTE FUNCTION "
        "smriti_fill_org('user_id', 'users', 'id')"
    )


def downgrade() -> None:
    op.drop_table("assistant_messages")
