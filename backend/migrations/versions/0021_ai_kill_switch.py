"""guardrails: app settings (the global AI switch); agent runs and questions can be stopped

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-22 20:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

RUN = ("running", "paused", "succeeded", "failed")
QUESTION = ("pending", "running", "answered", "unknown", "failed")


def _check(table: str, name: str, values: tuple[str, ...]) -> None:
    op.drop_constraint(name, table, type_="check")
    listed = ", ".join(f"'{v}'" for v in values)
    op.create_check_constraint(name, table, f"status IN ({listed})")


def upgrade() -> None:
    op.create_table(
        "app_settings",
        sa.Column("key", sa.String(length=100), nullable=False),
        sa.Column("value", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("reason", sa.String(length=2000), nullable=True),
        sa.ForeignKeyConstraint(["updated_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("key"),
    )
    op.add_column("agent_runs", sa.Column("stop_reason", sa.String(length=32), nullable=True))
    _check("agent_runs", "agent_run_status", (*RUN, "stopped"))
    _check("qa_questions", "qa_question_status", (*QUESTION, "stopped"))


def downgrade() -> None:
    op.execute("UPDATE qa_questions SET status = 'failed' WHERE status = 'stopped'")
    op.execute("UPDATE agent_runs SET status = 'failed' WHERE status = 'stopped'")
    _check("qa_questions", "qa_question_status", QUESTION)
    _check("agent_runs", "agent_run_status", RUN)
    op.drop_column("agent_runs", "stop_reason")
    op.drop_table("app_settings")
