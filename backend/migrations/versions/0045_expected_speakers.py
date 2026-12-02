"""How many people spoke in a meeting (plan 10.20): a target for diarization; and
Re-identify speakers: a diarized version made again from the same raw version records
the number asked for (`speakers_requested`), so only the normal diarization stays one
per raw version.

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-02 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("transcripts", sa.Column("speakers_requested", sa.Integer()))
    op.drop_index("uq_transcripts_one_diarized_per_raw", table_name="transcripts")
    op.create_index(
        "uq_transcripts_one_diarized_per_raw",
        "transcripts",
        ["derived_from_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'diarized' AND speakers_requested IS NULL"),
    )
    op.add_column("conversations", sa.Column("expected_speakers", sa.Integer()))
    op.create_check_constraint(
        "expected_speakers_range",
        "conversations",
        "expected_speakers IS NULL OR expected_speakers BETWEEN 1 AND 30",
    )


def downgrade() -> None:
    op.drop_constraint("expected_speakers_range", "conversations", type_="check")
    op.drop_column("conversations", "expected_speakers")
    op.drop_index("uq_transcripts_one_diarized_per_raw", table_name="transcripts")
    # Fails if a meeting was re-identified (two diarized versions of one raw version):
    # those versions must be dealt with by hand before going back.
    op.create_index(
        "uq_transcripts_one_diarized_per_raw",
        "transcripts",
        ["derived_from_id"],
        unique=True,
        postgresql_where=sa.text("kind = 'diarized'"),
    )
    op.drop_column("transcripts", "speakers_requested")
