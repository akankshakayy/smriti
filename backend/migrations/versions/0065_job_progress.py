"""What a running job is doing (plan 10.71): jobs.progress {step, done, total}.

Revision ID: 0065
Revises: 0064
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0065"
down_revision = "0064"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("jobs", sa.Column("progress", JSONB(), nullable=True))


def downgrade() -> None:
    op.drop_column("jobs", "progress")
