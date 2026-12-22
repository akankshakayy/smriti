"""Summarize again (plan 10.67): a transcript version may get a newer summary; the
older one is kept, marked `replaced_at`. At most one current summary per version.

Revision ID: 0063
Revises: 0062
"""

import sqlalchemy as sa
from alembic import op

revision = "0063"
down_revision = "0062"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("summaries", sa.Column("replaced_at", sa.DateTime(timezone=True)))
    op.drop_constraint("summaries_transcript_id_key", "summaries", type_="unique")
    op.create_index("ix_summaries_transcript_id", "summaries", ["transcript_id"])
    op.create_index(
        "uq_summaries_current",
        "summaries",
        ["transcript_id"],
        unique=True,
        postgresql_where=sa.text("replaced_at IS NULL"),
    )


def downgrade() -> None:
    # Only the current summary of each version can stay under the old rule.
    op.execute("DELETE FROM summaries WHERE replaced_at IS NOT NULL")
    op.drop_index("uq_summaries_current", table_name="summaries")
    op.drop_index("ix_summaries_transcript_id", table_name="summaries")
    op.create_unique_constraint("summaries_transcript_id_key", "summaries", ["transcript_id"])
    op.drop_column("summaries", "replaced_at")
