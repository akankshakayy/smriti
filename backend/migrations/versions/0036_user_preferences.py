"""user_preferences (plan 14.8, My Smriti): summary language, notification channel,
digest time and default views per user. The theme stays on users.ui_theme.

Revision ID: 0036
Revises: 0035
Create Date: 2026-11-27 12:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_preferences",
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("summary_language", sa.String(20), nullable=True),
        sa.Column("notification_channel", sa.String(20), nullable=False, server_default="in_app"),
        sa.Column("digest_time", sa.Time(), nullable=True),
        sa.Column("home_page", sa.String(20), nullable=False, server_default="my_smriti"),
        sa.Column("action_board_view", sa.String(20), nullable=False, server_default="mine"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.CheckConstraint(
            "summary_language IS NULL OR summary_language IN ('English', 'Hindi')",
            name="ck_user_preferences_summary_language",
        ),
        sa.CheckConstraint(
            "notification_channel IN ('in_app', 'email', 'teams')",
            name="ck_user_preferences_notification_channel",
        ),
        sa.CheckConstraint(
            "home_page IN ('my_smriti', 'conversations')", name="ck_user_preferences_home_page"
        ),
        sa.CheckConstraint(
            "action_board_view IN ('mine', 'all', 'meeting')",
            name="ck_user_preferences_action_board_view",
        ),
    )


def downgrade() -> None:
    op.drop_table("user_preferences")
