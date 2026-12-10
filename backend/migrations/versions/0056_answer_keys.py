"""Answer keys (plan 10.54-10.57): versioned labels of who spoke when per meeting
(`answer_key_versions`, append-only) and their scores (`answer_key_scores`, numbers
only). Both cascade with the meeting and carry the organization from it.

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-10 15:00:00
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0056"
down_revision: str | None = "0055"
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


def _meeting() -> sa.Column:
    return sa.Column(
        "conversation_id",
        sa.Uuid(),
        sa.ForeignKey("conversations.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )


def _created() -> sa.Column:
    return sa.Column(
        "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
    )


def _trigger(table: str) -> None:
    op.execute(
        f"CREATE TRIGGER smriti_org_{table} BEFORE INSERT OR UPDATE OF organization_id, "
        f"conversation_id ON {table} FOR EACH ROW EXECUTE FUNCTION "
        "smriti_fill_org('conversation_id', 'conversations', 'id')"
    )


def upgrade() -> None:
    op.create_table(
        "answer_key_versions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _meeting(),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("source", sa.String(20), nullable=False),
        sa.Column("lines", JSONB(), nullable=False),
        sa.Column("labelled", JSONB(), nullable=False),
        sa.Column("created_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        _org("answer_key_versions"),
        _created(),
        sa.UniqueConstraint("conversation_id", "number"),
    )
    _trigger("answer_key_versions")
    # A version is history: added, never changed (the function exists since 0030).
    op.execute(
        "CREATE TRIGGER answer_key_versions_no_update BEFORE UPDATE ON answer_key_versions "
        "FOR EACH ROW EXECUTE FUNCTION reject_correction_update()"
    )
    op.create_table(
        "answer_key_scores",
        sa.Column("id", sa.Uuid(), primary_key=True),
        _meeting(),
        sa.Column("key_number", sa.Integer(), nullable=False),
        sa.Column("kind", sa.String(30), nullable=False),
        sa.Column("result", JSONB(), nullable=False),
        sa.Column("requested_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        _org("answer_key_scores"),
        _created(),
    )
    _trigger("answer_key_scores")


def downgrade() -> None:
    op.drop_table("answer_key_scores")
    op.drop_table("answer_key_versions")
