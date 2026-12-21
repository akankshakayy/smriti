"""The Smriti Assistant acts (plan 11.8): each message records how it was handled
(help / act / ask / refuse), a short line for the person and the actions it took or
proposed (tool, risk, approval id; names are looked up when read, never stored here).

Revision ID: 0061
Revises: 0060
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0061"
down_revision = "0060"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("assistant_messages", sa.Column("mode", sa.String(10), nullable=True))
    op.add_column("assistant_messages", sa.Column("say", sa.Text(), nullable=True))
    op.add_column(
        "assistant_messages",
        sa.Column("actions", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("assistant_messages", "actions")
    op.drop_column("assistant_messages", "say")
    op.drop_column("assistant_messages", "mode")
