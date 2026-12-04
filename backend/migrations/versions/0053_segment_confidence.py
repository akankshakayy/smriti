"""Unclear lines (plan 10.37): `transcript_segments.confidence`, how sure the
recognizer was of a raw line (set once when the raw version is written; raw rows are
never changed afterwards).

Revision ID: 0053
Revises: 0052
Create Date: 2026-12-04 17:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0053"
down_revision: str | None = "0052"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("transcript_segments", sa.Column("confidence", sa.Float(), nullable=True))


def downgrade() -> None:
    op.drop_column("transcript_segments", "confidence")
