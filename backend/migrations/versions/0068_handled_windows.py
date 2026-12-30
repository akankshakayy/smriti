"""Where the separation library stopped on a recording, and what was done instead
(plan 10.78): shown on the meeting page when speakers were told apart in a simpler way.

Revision ID: 0068
Revises: 0067
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0068"
down_revision = "0067"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("transcripts", sa.Column("handled_windows", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("transcripts", "handled_windows")
