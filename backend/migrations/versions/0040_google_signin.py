"""Google sign-in (plan 3.10): outside identities linked to users, server-side state of
each sign-in attempt (state, nonce, PKCE verifier, hand-off code; hashed where they are
secrets), and an absolute end for every sign-in on refresh tokens.

Revision ID: 0040
Revises: 0039
Create Date: 2026-11-30 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_identities",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("subject", sa.String(255), nullable=False),
        sa.Column("email", sa.String(254), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("provider", "subject"),
    )
    op.create_index("ix_user_identities_user_id", "user_identities", ["user_id"])
    op.create_table(
        "oidc_login_attempts",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("state_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("browser_hash", sa.String(64), nullable=False),
        sa.Column("nonce", sa.String(128), nullable=False),
        sa.Column("code_verifier", sa.String(128), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE")),
        sa.Column("handoff_hash", sa.String(64), unique=True),
        sa.Column("handoff_expires_at", sa.DateTime(timezone=True)),
        sa.Column("handoff_used_at", sa.DateTime(timezone=True)),
    )
    op.add_column("refresh_tokens", sa.Column("session_expires_at", sa.DateTime(timezone=True)))
    # Sessions open at upgrade time end within 8 hours (or sooner, at their own expiry).
    op.execute(
        "UPDATE refresh_tokens SET session_expires_at = "
        "LEAST(expires_at, now() + interval '8 hours')"
    )
    op.alter_column("refresh_tokens", "session_expires_at", nullable=False)


def downgrade() -> None:
    op.drop_column("refresh_tokens", "session_expires_at")
    op.drop_table("oidc_login_attempts")
    op.drop_index("ix_user_identities_user_id", table_name="user_identities")
    op.drop_table("user_identities")
