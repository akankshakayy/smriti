"""actions: status proposals from later meetings, and follow-up records

Revision ID: 0027
Revises: 0026
Create Date: 2026-11-23 03:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _jsonb() -> postgresql.JSONB:
    return postgresql.JSONB(astext_type=sa.Text())


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "action_point_status_proposals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("action_point_id", sa.Uuid(), nullable=False),
        sa.Column("assignee_id", sa.Uuid(), nullable=True),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column(
            "proposed_status",
            sa.Enum(
                "pending",
                "in_progress",
                "blocked",
                "done",
                name="assignee_status",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),  # fmt: skip
            nullable=False,
        ),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("segment_ids", _jsonb(), nullable=False),
        sa.Column("snapshot_id", sa.Uuid(), nullable=True),
        sa.Column("verify_snapshot_id", sa.Uuid(), nullable=True),
        sa.Column(
            "state",
            sa.Enum(
                "pending",
                "confirmed",
                "rejected",
                name="proposal_state",
                native_enum=False,
                create_constraint=True,
                length=16,
            ),  # fmt: skip
            nullable=False,
        ),
        sa.Column("decided_by", sa.Uuid(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        _now("created_at"),
        sa.ForeignKeyConstraint(["action_point_id"], ["action_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["assignee_id"], ["action_point_assignees.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["snapshot_id"], ["llm_snapshots.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["verify_snapshot_id"], ["llm_snapshots.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["decided_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("action_point_id", "conversation_id"):
        op.create_index(
            op.f(f"ix_action_point_status_proposals_{column}"),
            "action_point_status_proposals",
            [column],
        )
    op.create_table(
        "action_follow_ups",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("transcript_id", sa.Uuid(), nullable=False),
        sa.Column("candidates", _jsonb(), nullable=False),
        sa.Column("calls", _jsonb(), nullable=False),
        sa.Column("dropped", _jsonb(), nullable=False),
        sa.Column("proposals", sa.Integer(), nullable=False),
        sa.Column("mentions", sa.Integer(), nullable=False),
        sa.Column("dependencies", sa.Integer(), nullable=False),
        _now("created_at"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["transcript_id"], ["transcripts.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("transcript_id"),
    )
    op.create_index(
        op.f("ix_action_follow_ups_conversation_id"), "action_follow_ups", ["conversation_id"]
    )


def downgrade() -> None:
    op.drop_table("action_follow_ups")
    op.drop_table("action_point_status_proposals")
