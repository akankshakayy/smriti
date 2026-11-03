"""raw transcripts can be re-made as new versions

A conversation may now have several raw ASR versions (a re-transcription adds
one next to the old, never over it; CLAUDE.md rule 2). Diarization runs once per
raw version instead of once per conversation.

Revision ID: 0009
Revises: 0008
Create Date: 2026-11-03 14:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009"
down_revision: str | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.drop_index("uq_transcripts_one_raw_asr", table_name="transcripts")
    op.drop_index("uq_transcripts_one_diarized", table_name="transcripts")
    op.create_index(
        "uq_transcripts_one_diarized_per_raw",
        "transcripts",
        ["derived_from_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'diarized'"),
    )


def downgrade() -> None:
    # Fails if a conversation already has several versions: remove the newer
    # ones first (that is the data this revision exists to allow).
    op.drop_index("uq_transcripts_one_diarized_per_raw", table_name="transcripts")
    op.create_index(
        "uq_transcripts_one_diarized",
        "transcripts",
        ["conversation_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'diarized'"),
    )
    op.create_index(
        "uq_transcripts_one_raw_asr",
        "transcripts",
        ["conversation_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'raw_asr'"),
    )
