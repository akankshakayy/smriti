"""transcription fallback: why a version was not made by the first provider, and
the Sarvam credit meter (audio seconds per provider per day; plan 4.11)

Revision ID: 0034
Revises: 0033
Create Date: 2026-11-24 16:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0034"
down_revision: str | None = "0033"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("transcripts", sa.Column("fallback_reason", sa.String(40), nullable=True))
    # Billing history, deliberately not linked to meetings: deleting a meeting must
    # not change what was used (and the table holds no meeting data).
    op.create_table(
        "provider_usage_days",
        sa.Column("provider", sa.String(40), primary_key=True),
        sa.Column("day", sa.Date(), primary_key=True),
        sa.Column("seconds", sa.Float(), nullable=False, server_default="0"),
        sa.Column("requests", sa.Integer(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_table("provider_usage_days")
    op.drop_column("transcripts", "fallback_reason")
