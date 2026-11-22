"""pii: spans of spoken PII in transcript segments, and screened versions

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-22 21:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "pii_spans",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("transcript_id", sa.Uuid(), nullable=False),
        sa.Column("segment_id", sa.Uuid(), nullable=False),
        sa.Column("start", sa.Integer(), nullable=False),
        sa.Column("end", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("detector_version", sa.Integer(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["transcript_id"], ["transcripts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["segment_id"], ["transcript_segments.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_pii_spans_conversation_id"), "pii_spans", ["conversation_id"])
    op.create_index(op.f("ix_pii_spans_transcript_id"), "pii_spans", ["transcript_id"])
    op.create_index("ix_pii_spans_segment", "pii_spans", ["segment_id"])
    op.create_table(
        "pii_screenings",
        sa.Column("transcript_id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("detector_version", sa.Integer(), nullable=False),
        sa.Column("span_count", sa.Integer(), nullable=False),
        sa.Column(
            "screened_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(["transcript_id"], ["transcripts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("transcript_id"),
    )
    op.create_index(
        op.f("ix_pii_screenings_conversation_id"), "pii_screenings", ["conversation_id"]
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_pii_screenings_conversation_id"), table_name="pii_screenings")
    op.drop_table("pii_screenings")
    op.drop_index("ix_pii_spans_segment", table_name="pii_spans")
    op.drop_index(op.f("ix_pii_spans_transcript_id"), table_name="pii_spans")
    op.drop_index(op.f("ix_pii_spans_conversation_id"), table_name="pii_spans")
    op.drop_table("pii_spans")
