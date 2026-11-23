"""every transcript version records its speech recognizer (CLAUDE.md rule 1)

Revision ID: 0033
Revises: 0032
Create Date: 2026-11-23 19:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0033"
down_revision: str | None = "0032"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("transcripts", sa.Column("provider", sa.String(40), nullable=True))
    # Raw versions made so far came from faster-whisper (their model says so); the
    # versions derived from them carry the same text, so the same recognizer.
    op.execute(
        "UPDATE transcripts SET provider = 'faster_whisper' "
        "WHERE kind = 'raw_asr' AND model LIKE 'faster-whisper:%'"
    )
    op.execute("""
        WITH RECURSIVE chain AS (
            SELECT id, provider FROM transcripts WHERE kind = 'raw_asr' AND provider IS NOT NULL
            UNION ALL
            SELECT t.id, chain.provider
            FROM transcripts t JOIN chain ON t.derived_from_id = chain.id
        )
        UPDATE transcripts t SET provider = chain.provider
        FROM chain WHERE t.id = chain.id AND t.provider IS NULL
    """)


def downgrade() -> None:
    op.drop_column("transcripts", "provider")
