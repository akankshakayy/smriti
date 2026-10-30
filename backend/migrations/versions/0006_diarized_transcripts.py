"""diarized transcripts

Revision ID: 0006
Revises: 0005
Create Date: 2026-10-30 15:40:00.000000
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_constraint("transcript_kind", "transcripts", type_="check")
    op.create_check_constraint("transcript_kind", "transcripts", "kind IN ('raw_asr', 'diarized')")
    op.add_column("transcripts", sa.Column("derived_from_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "transcripts_derived_from_id_fkey",
        "transcripts",
        "transcripts",
        ["derived_from_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "uq_transcripts_one_diarized",
        "transcripts",
        ["conversation_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'diarized'"),
    )
    op.add_column("transcript_segments", sa.Column("source_segment_id", sa.Uuid(), nullable=True))
    op.create_foreign_key(
        "transcript_segments_source_segment_id_fkey",
        "transcript_segments",
        "transcript_segments",
        ["source_segment_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        op.f("ix_transcript_segments_source_segment_id"),
        "transcript_segments",
        ["source_segment_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(
        op.f("ix_transcript_segments_source_segment_id"), table_name="transcript_segments"
    )
    op.drop_constraint(
        "transcript_segments_source_segment_id_fkey", "transcript_segments", type_="foreignkey"
    )
    op.drop_column("transcript_segments", "source_segment_id")
    op.drop_index(
        "uq_transcripts_one_diarized",
        table_name="transcripts",
        postgresql_where=sa.text("kind = 'diarized'"),
    )
    op.drop_constraint("transcripts_derived_from_id_fkey", "transcripts", type_="foreignkey")
    op.drop_column("transcripts", "derived_from_id")
    # Diarized versions cannot exist under the old constraint.
    op.execute("DELETE FROM transcripts WHERE kind = 'diarized'")
    op.drop_constraint("transcript_kind", "transcripts", type_="check")
    op.create_check_constraint("transcript_kind", "transcripts", "kind IN ('raw_asr')")
