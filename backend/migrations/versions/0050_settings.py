"""Settings area (plan 14.13): profile photo, time zone, notification choices, and
which device each sign-in session is on.

- users: `avatar_key` / `avatar_content_type` (the photo lives in Storage).
- user_preferences: `time_zone` (IANA name; NULL = the organization's LOCAL_TIMEZONE)
  and `muted_notifications` (kinds the person turned off; safety notices cannot be).
- refresh_tokens: `session_id` (one per sign-in, carried over on rotation and named in
  the access token, so signing a session out ends it at once), `session_started_at`
  and `user_agent` (shown as the device).

Revision ID: 0050
Revises: 0049
Create Date: 2026-12-03 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0050"
down_revision: str | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("users", sa.Column("avatar_key", sa.String(300), nullable=True))
    op.add_column("users", sa.Column("avatar_content_type", sa.String(32), nullable=True))
    op.add_column("user_preferences", sa.Column("time_zone", sa.String(64), nullable=True))
    op.add_column(
        "user_preferences",
        sa.Column(
            "muted_notifications",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.add_column("refresh_tokens", sa.Column("session_id", sa.Uuid(), nullable=True))
    op.add_column(
        "refresh_tokens",
        sa.Column("session_started_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column("refresh_tokens", sa.Column("user_agent", sa.String(300), nullable=True))
    op.create_index("ix_refresh_tokens_session_id", "refresh_tokens", ["session_id"])


def downgrade() -> None:
    op.drop_index("ix_refresh_tokens_session_id", table_name="refresh_tokens")
    op.drop_column("refresh_tokens", "user_agent")
    op.drop_column("refresh_tokens", "session_started_at")
    op.drop_column("refresh_tokens", "session_id")
    op.drop_column("user_preferences", "muted_notifications")
    op.drop_column("user_preferences", "time_zone")
    op.drop_column("users", "avatar_content_type")
    op.drop_column("users", "avatar_key")
