"""The organization's language for summaries and action points (plan 10.18).

NULL = SUMMARY_LANGUAGE (English). A meeting owner's preference may still choose
another language for summaries.

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-02 16:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("organizations", sa.Column("summary_language", sa.String(20)))
    op.create_check_constraint(
        "summary_language_known",
        "organizations",
        "summary_language IS NULL OR summary_language IN ('English', 'Hindi')",
    )


def downgrade() -> None:
    op.drop_constraint("summary_language_known", "organizations", type_="check")
    op.drop_column("organizations", "summary_language")
