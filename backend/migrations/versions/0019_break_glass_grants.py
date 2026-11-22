"""access: break-glass grants (admins read a conversation only with a reason, for a time)

Revision ID: 0019
Revises: 0018
Create Date: 2026-11-22 16:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0019"
down_revision: str | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "break_glass_grants",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("admin_id", sa.Uuid(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_by", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(["conversation_id"], ["conversations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["admin_id"], ["users.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["revoked_by"], ["users.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_break_glass_grants_conversation_id"), "break_glass_grants", ["conversation_id"]
    )
    op.create_index(
        "ix_break_glass_grants_admin_conversation",
        "break_glass_grants",
        ["admin_id", "conversation_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_break_glass_grants_admin_conversation", table_name="break_glass_grants")
    op.drop_index(op.f("ix_break_glass_grants_conversation_id"), table_name="break_glass_grants")
    op.drop_table("break_glass_grants")
