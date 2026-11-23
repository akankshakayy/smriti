"""light / dark / system theme saved per user

Revision ID: 0031
Revises: 0030
Create Date: 2026-11-23 14:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "users", sa.Column("ui_theme", sa.String(8), nullable=False, server_default="system")
    )
    op.create_check_constraint("ui_theme_valid", "users", "ui_theme IN ('light', 'dark', 'system')")


def downgrade() -> None:
    op.drop_constraint("ui_theme_valid", "users", type_="check")
    op.drop_column("users", "ui_theme")
