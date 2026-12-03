"""Transcript script views (plan 10.29): `segment_scripts` (a line's text in Roman
letters or as an English machine translation, derived from its redacted text; raw
rows unchanged) and `transcript_view_choices` (which view a person last chose for a
meeting). Both cascade with the meeting.

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-03 18:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0048"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _org(table: str) -> sa.Column:
    return sa.Column(
        "organization_id",
        sa.Uuid(),
        sa.ForeignKey("organizations.id", ondelete="RESTRICT", name=f"fk_{table}_organization_id"),
        nullable=False,
        index=True,
    )


def _trigger(table: str) -> None:
    op.execute(
        f"CREATE TRIGGER smriti_org_{table} BEFORE INSERT OR UPDATE OF "
        f"organization_id, conversation_id ON {table} FOR EACH ROW "
        "EXECUTE FUNCTION smriti_fill_org('conversation_id', 'conversations', 'id')"
    )


def upgrade() -> None:
    op.create_table(
        "segment_scripts",
        sa.Column(
            "segment_id",
            sa.Uuid(),
            sa.ForeignKey("transcript_segments.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("script", sa.String(16), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column("text", sa.Text(), nullable=False),
        # SHA-256 of the redacted text it was made from: a corrected line is stale.
        sa.Column("source_sha256", sa.String(64), nullable=False),
        sa.Column("converter", sa.String(120), nullable=False),
        _org("segment_scripts"),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("script IN ('roman', 'english')", name="ck_segment_scripts_script"),
    )
    _trigger("segment_scripts")
    op.create_table(
        "transcript_view_choices",
        sa.Column(
            "user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
        ),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("script", sa.String(16), nullable=False),
        _org("transcript_view_choices"),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint(
            "script IN ('roman', 'original', 'english')", name="ck_transcript_view_script"
        ),
    )
    _trigger("transcript_view_choices")


def downgrade() -> None:
    op.drop_table("transcript_view_choices")
    op.drop_table("segment_scripts")
