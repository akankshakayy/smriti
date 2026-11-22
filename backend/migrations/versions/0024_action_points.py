"""actions: action points across meetings, per-assignee status, deadline history,
dependencies and mentions

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-22 23:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _enum(name: str, *values: str, length: int = 16) -> sa.Enum:
    return sa.Enum(*values, name=name, native_enum=False, create_constraint=True, length=length)


def _jsonb() -> postgresql.JSONB:
    return postgresql.JSONB(astext_type=sa.Text())


def _now(name: str) -> sa.Column:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def upgrade() -> None:
    op.create_table(
        "action_points",
        sa.Column("id", sa.Uuid(), nullable=False),
        _now("created_at"),
        _now("updated_at"),
        sa.Column("title", sa.String(length=500), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("workspace_id", sa.Uuid(), nullable=True),
        sa.Column("origin_conversation_id", sa.Uuid(), nullable=False),
        sa.Column("transcript_id", sa.Uuid(), nullable=True),
        sa.Column("evidence_segment_ids", _jsonb(), nullable=False),
        sa.Column(
            "status",
            _enum("action_status", "open", "in_progress", "blocked", "overdue", "done", "dropped"),
            nullable=False,
        ),
        sa.Column("snapshot_id", sa.Uuid(), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("closed_by", sa.Uuid(), nullable=True),
        sa.Column("closed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("close_reason", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "created_by IS NOT NULL OR jsonb_array_length(evidence_segment_ids) > 0",
            name="action_point_needs_evidence",
        ),
        sa.ForeignKeyConstraint(["workspace_id"], ["workspaces.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["origin_conversation_id"], ["conversations.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["transcript_id"], ["transcripts.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["snapshot_id"], ["llm_snapshots.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["closed_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_action_points_workspace_id"), "action_points", ["workspace_id"])
    op.create_index(
        op.f("ix_action_points_origin_conversation_id"), "action_points", ["origin_conversation_id"]
    )
    op.create_table(
        "action_point_assignees",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("action_point_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("person_id", sa.Uuid(), nullable=True),
        sa.Column("display_name", sa.String(length=200), nullable=False),
        sa.Column("speaker_label", sa.String(length=100), nullable=True),
        sa.Column("confirmed", sa.Boolean(), nullable=False),
        sa.Column(
            "status",
            _enum("assignee_status", "pending", "in_progress", "blocked", "done"),
            nullable=False,
        ),
        sa.Column("evidence_segment_ids", _jsonb(), nullable=False),
        _now("created_at"),
        _now("updated_at"),
        sa.ForeignKeyConstraint(["action_point_id"], ["action_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["person_id"], ["people.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_action_point_assignees_action_point_id"),
        "action_point_assignees",
        ["action_point_id"],
    )
    op.create_index(
        op.f("ix_action_point_assignees_user_id"), "action_point_assignees", ["user_id"]
    )
    op.create_table(
        "action_point_deadlines",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("action_point_id", sa.Uuid(), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=True),
        sa.Column("stated_as", sa.String(length=200), nullable=True),
        sa.Column("quote", sa.Text(), nullable=True),
        sa.Column(
            "source", _enum("deadline_source", "stated", "smriti_set", "manual"), nullable=False
        ),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("evidence_segment_ids", _jsonb(), nullable=False),
        sa.Column(
            "acceptance",
            _enum("deadline_acceptance", "binding", "pending", "accepted", "changed"),
            nullable=False,
        ),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("set_by", sa.Uuid(), nullable=True),
        sa.Column("accepted_by", sa.Uuid(), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        _now("created_at"),
        sa.CheckConstraint(
            "source <> 'stated' OR jsonb_array_length(evidence_segment_ids) > 0",
            name="stated_deadline_needs_evidence",
        ),
        sa.CheckConstraint(
            "source <> 'smriti_set' OR (reason IS NOT NULL AND length(btrim(reason)) > 0)",
            name="smriti_deadline_needs_reason",
        ),
        sa.ForeignKeyConstraint(["action_point_id"], ["action_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["set_by"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["accepted_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_action_point_deadlines_action_point_id"),
        "action_point_deadlines",
        ["action_point_id"],
    )
    op.create_index(
        "uq_action_point_active_deadline",
        "action_point_deadlines",
        ["action_point_id"],
        unique=True,
        postgresql_where=sa.text("active"),
    )
    op.create_table(
        "action_point_dependencies",
        sa.Column("action_point_id", sa.Uuid(), nullable=False),
        sa.Column("blocked_by_id", sa.Uuid(), nullable=False),
        sa.Column("evidence_segment_ids", _jsonb(), nullable=False),
        _now("created_at"),
        sa.CheckConstraint("action_point_id <> blocked_by_id", name="no_self_dependency"),
        sa.ForeignKeyConstraint(["action_point_id"], ["action_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["blocked_by_id"], ["action_points.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("action_point_id", "blocked_by_id"),
    )
    op.create_index(
        op.f("ix_action_point_dependencies_blocked_by_id"),
        "action_point_dependencies",
        ["blocked_by_id"],
    )
    op.create_table(
        "action_point_mentions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("action_point_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("segment_ids", _jsonb(), nullable=False),
        _now("created_at"),
        sa.ForeignKeyConstraint(["action_point_id"], ["action_points.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("action_point_id", "conversation_id"),
    )
    op.create_index(
        op.f("ix_action_point_mentions_action_point_id"),
        "action_point_mentions",
        ["action_point_id"],
    )
    op.create_index(
        op.f("ix_action_point_mentions_conversation_id"),
        "action_point_mentions",
        ["conversation_id"],
    )


def downgrade() -> None:
    for table in (
        "action_point_mentions",
        "action_point_dependencies",
        "action_point_deadlines",
        "action_point_assignees",
        "action_points",
    ):
        op.drop_table(table)
