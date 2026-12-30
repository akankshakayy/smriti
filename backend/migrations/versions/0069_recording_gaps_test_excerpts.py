"""Minutes missing from a recording (plan 12.10) and the release check's short, sealed
excerpts of real recordings (plan 10.80).

Revision ID: 0069
Revises: 0068
"""

import sqlalchemy as sa
from alembic import op

revision = "0069"
down_revision = "0068"
branch_labels = None
depends_on = None

TABLES = ("recording_gaps", "test_excerpts")


def _common() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column(
            "conversation_id",
            sa.Uuid(),
            sa.ForeignKey("conversations.id", ondelete="CASCADE"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "organization_id",
            sa.Uuid(),
            sa.ForeignKey("organizations.id", ondelete="RESTRICT"),
            nullable=False,
            index=True,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "recording_gaps",
        *_common(),
        sa.Column("part", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True)),
        sa.Column("reason", sa.String(12), nullable=False),
        sa.UniqueConstraint("conversation_id", "started_at", name="uq_recording_gap"),
        sa.CheckConstraint(
            "reason IN ('slept', 'no_sound', 'stopped')", name="recording_gap_reason"
        ),
        sa.CheckConstraint(
            "ended_at IS NULL OR ended_at >= started_at", name="recording_gap_times"
        ),
    )
    op.create_table(
        "test_excerpts",
        *_common(),
        sa.Column("kind", sa.String(12), nullable=False),
        sa.Column("start_ms", sa.Integer(), nullable=False),
        sa.Column("end_ms", sa.Integer(), nullable=False),
        sa.Column("storage_key", sa.String(500), nullable=False, unique=True),
        sa.UniqueConstraint("conversation_id", "start_ms", "end_ms", name="uq_test_excerpt"),
        sa.CheckConstraint("kind IN ('recording', 'window')", name="test_excerpt_kind"),
        sa.CheckConstraint("end_ms > start_ms", name="test_excerpt_times"),
    )
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER smriti_org_{table} BEFORE INSERT OR UPDATE OF "
            f"organization_id, conversation_id ON {table} FOR EACH ROW EXECUTE FUNCTION "
            "smriti_fill_org('conversation_id', 'conversations', 'id')"
        )


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
