"""telemetry events

What people do with Smriti's output (edits with before/after text and edit
distance, copies, acceptances, questions, approval decisions), written in the
background by smriti_backend.telemetry. Deleted with their conversation (they
can hold its text).

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-03 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EVENT_TYPES = (
    "transcript_edited",
    "summary_item_edited",
    "answer_copied",
    "summary_accepted",
    "question_asked",
    "approval_decided",
)


def upgrade() -> None:
    op.create_table(
        "telemetry_events",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column(
            "event_type",
            sa.Enum(
                *EVENT_TYPES,
                name="telemetry_event_type",
                native_enum=False,
                create_constraint=True,
                length=32,
            ),
            nullable=False,
        ),  # fmt: skip
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("conversation_id", sa.Uuid(), nullable=True),
        sa.Column("resource_type", sa.String(length=50), nullable=True),
        sa.Column("resource_id", sa.String(length=100), nullable=True),
        sa.Column("before_text", sa.Text(), nullable=True),
        sa.Column("after_text", sa.Text(), nullable=True),
        sa.Column("edit_distance", sa.Integer(), nullable=True),
        sa.Column("properties", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_telemetry_events_type_time", "telemetry_events", ["event_type", "occurred_at"]
    )
    op.create_index(op.f("ix_telemetry_events_user_id"), "telemetry_events", ["user_id"])
    op.create_index(
        op.f("ix_telemetry_events_conversation_id"), "telemetry_events", ["conversation_id"]
    )


def downgrade() -> None:
    op.drop_table("telemetry_events")
