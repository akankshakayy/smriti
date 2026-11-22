"""qa: questions about past meetings and their cited answers

Revision ID: 0018
Revises: 0017
Create Date: 2026-11-22 10:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0018"
down_revision: str | None = "0017"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = ("pending", "running", "answered", "unknown", "failed")


def upgrade() -> None:
    op.create_table(
        "qa_questions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("question", sa.Text(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("switches", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                *STATUSES,
                name="qa_question_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),
            nullable=False,
        ),
        sa.Column("job_id", sa.Uuid(), nullable=True),
        sa.Column("run_id", sa.Uuid(), nullable=True),
        sa.Column("claims", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("sources", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("searches", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("dropped", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["job_id"], ["jobs.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["run_id"], ["agent_runs.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_qa_questions_user_id"), "qa_questions", ["user_id"])
    op.create_index(op.f("ix_qa_questions_conversation_id"), "qa_questions", ["conversation_id"])
    op.create_table(
        "qa_question_sources",
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.ForeignKeyConstraint(["question_id"], ["qa_questions.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("question_id", "conversation_id"),
    )
    op.create_index(
        op.f("ix_qa_question_sources_conversation_id"), "qa_question_sources", ["conversation_id"]
    )
    # An answer holds text of every meeting it cites: when one of them is deleted
    # (its link cascades away), the answer goes too.
    op.execute(
        """
        CREATE FUNCTION qa_question_sources_drop_question() RETURNS trigger AS $$
        BEGIN
            DELETE FROM qa_questions WHERE id = OLD.question_id;
            RETURN OLD;
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """
        CREATE TRIGGER qa_question_sources_cascade
        AFTER DELETE ON qa_question_sources
        FOR EACH ROW EXECUTE FUNCTION qa_question_sources_drop_question()
        """
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER qa_question_sources_cascade ON qa_question_sources")
    op.execute("DROP FUNCTION qa_question_sources_drop_question()")
    op.drop_index(op.f("ix_qa_question_sources_conversation_id"), table_name="qa_question_sources")
    op.drop_table("qa_question_sources")
    op.drop_index(op.f("ix_qa_questions_conversation_id"), table_name="qa_questions")
    op.drop_index(op.f("ix_qa_questions_user_id"), table_name="qa_questions")
    op.drop_table("qa_questions")
